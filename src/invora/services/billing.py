"""Биллинг: бесплатная квота, предоплаченный баланс, пакеты.

ЧТО ЗДЕСЬ РЕШАЕТСЯ. Три вопроса, на которые раньше не отвечал никто:
сколько инвойсов мерчант может выставить бесплатно, что происходит, когда
бесплатные кончились, и как он пополняет баланс. До этого модуля
предоплаченные пакеты начислялись вручную из админ-пульта, а списания
не существовало вовсе — то есть продавать было нечего.

ГДЕ СТОИТ СПИСАНИЕ. Внутри создания инвойса, а не в обработчике бота:
инвойсы создаются и через API, и через тестовый платёж, и обойти списание
через другой вход было бы дырой.

ПОЧЕМУ БАЛАНС СЧИТАЕТСЯ, А НЕ ХРАНИТСЯ. Отдельное поле «баланс» рано или
поздно разойдётся с журналом движений. Сумма по журналу — единственное место
правды, а объёмы здесь таковы, что считать дешевле, чем сверять.
"""

from __future__ import annotations

import logging
import secrets
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from invora.core.assets import get_asset
from invora.core.tariffs import (
    CURRENCY,
    DECIMALS,
    FREE_INVOICES_PER_MONTH,
    GRACE_DAYS,
    Package,
    find_package,
    price_per_invoice_minor,
)
from invora.i18n import language, package_title, recipient, t
from invora.db.models import (
    Invoice,
    InvoiceStatus,
    LedgerEntry,
    LedgerKind,
    Merchant,
    MerchantStatus,
    Plan,
    Wallet,
    utcnow,
)

logger = logging.getLogger(__name__)

#: Валюта платежей Telegram. Звёзды приходят только в ней.
STARS_CURRENCY = "XTR"

#: Состояния счёта, по которым ещё можно заплатить.
#:
#: Всё остальное (истёк, отменён) показывать как действующий счёт нельзя:
#: платёж по нему не сопоставится, и начислить пакет будет не по чему.
_ACTIVE_TOPUP_STATUSES = frozenset(
    {
        InvoiceStatus.PENDING,
        InvoiceStatus.PARTIAL,
        InvoiceStatus.CONFIRMING,
    }
)

#: Telegram ID служебного мерчанта, на чьи кошельки приходят наши деньги.
#:
#: Зачем отдельный мерчант, а не «просто адрес в настройке»: инвойсы, счета,
#: сопоставление платежей и подтверждения уже работают для мерчантов, и
#: заводить второй, параллельный механизм ради приёма наших денег значило бы
#: написать то же самое дважды — и однажды починить только в одном месте.
#:
#: Значение заведомо недостижимо для настоящего Telegram ID.
SERVICE_TELEGRAM_ID = 10**15

#: Заголовок служебного мерчанта в базе.
SERVICE_TITLE = "Invora (служебный)"


class BillingError(Exception):
    """Действие невозможно, причина понятна пользователю."""


class AlreadyGrantedError(BillingError):
    """Пакет по этому платежу уже начислен.

    ОТДЕЛЬНЫЙ ТИП, А НЕ ТЕКСТ. Повторная доставка платежа от Telegram — обычное
    дело, и обработчик отличает её от настоящего отказа. Раньше он искал
    подстроку «уже начислен» в сообщении об ошибке, и это ломалось бы от любой
    правки текста: сообщение поменяли — и повтор стал бы выглядеть как отказ
    с предупреждением мерчанту, который ничего не терял. Тип исключения
    от текста не зависит.
    """

    def __init__(self, message: str = "этот платёж уже начислен") -> None:
        super().__init__(message)


@dataclass(frozen=True, slots=True)
class QuotaState:
    """Состояние тарифа и баланса мерчанта."""

    plan: str
    free_limit: int
    used_this_month: int
    balance_minor: int
    price_per_invoice_minor: int
    #: Когда закончился грейс-период. None означает, что он не идёт.
    grace_until: datetime | None = None
    #: Мешает ли что-то выставлять новые счета.
    blocked: bool = False
    reason: str | None = None

    @property
    def free_left(self) -> int:
        return max(0, self.free_limit - self.used_this_month)

    @property
    def beyond_free(self) -> int:
        """Сколько инвойсов в этом месяце выставлено сверх бесплатных."""
        return max(0, self.used_this_month - self.free_limit)

    @property
    def in_grace(self) -> bool:
        return self.grace_until is not None and not self.blocked


async def balance_minor(session: AsyncSession, merchant_id: int) -> int:
    """Предоплаченный баланс мерчанта по журналу движений."""
    total = await session.scalar(
        select(func.sum(LedgerEntry.amount_minor)).where(
            LedgerEntry.merchant_id == merchant_id
        )
    )
    return int(total or 0)


async def ledger_movements(
    session: AsyncSession, merchant_id: int, *, limit: int = 5
) -> list[LedgerEntry]:
    """Последние движения баланса — чтобы мерчант видел, откуда что взялось."""
    return list(
        (
            await session.execute(
                select(LedgerEntry)
                .where(LedgerEntry.merchant_id == merchant_id)
                .order_by(LedgerEntry.created_at.desc(), LedgerEntry.id.desc())
                .limit(limit)
            )
        )
        .scalars()
        .all()
    )


async def invoices_this_month(
    session: AsyncSession, merchant_id: int, *, now: datetime | None = None
) -> int:
    """Сколько счетов выставлено с начала календарного месяца.

    Считаются ВСЕ выставленные счета, включая истёкшие и неоплаченные:
    работа по ним уже сделана — адрес и сумма заняты, цепь прочитана.
    Тонкая «справедливость» вроде «не считать неоплаченные» сделала бы лимит
    непредсказуемым, а предсказуемость здесь дороже.
    """
    current = now or utcnow()
    start = current.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    total = await session.scalar(
        select(func.count(Invoice.id)).where(
            Invoice.merchant_id == merchant_id, Invoice.created_at >= start
        )
    )
    return int(total or 0)


async def _last_movement_at(
    session: AsyncSession, merchant_id: int
) -> datetime | None:
    """Когда мерчант последний раз ТРАТИЛ баланс.

    Отсчёт грейса идёт от последнего списания, а не от любого движения.
    Разница существенная: подарок владельца сервиса или разовое начисление
    не должны продлевать грейс — иначе он продлевается бесконечно, и сервис
    работает бесплатно. Списание же означает ровно то, что нужно: «деньги
    кончились вот тогда».
    """
    return await session.scalar(
        select(func.max(LedgerEntry.created_at)).where(
            LedgerEntry.merchant_id == merchant_id,
            LedgerEntry.kind == LedgerKind.CHARGE,
        )
    )


async def quota_state(
    session: AsyncSession, merchant: Merchant, *, now: datetime | None = None
) -> QuotaState:
    """Собрать состояние тарифа: сколько осталось и что мешает работать."""
    current = now or utcnow()
    used = await invoices_this_month(session, merchant.id, now=current)
    balance = await balance_minor(session, merchant.id)
    plan = getattr(merchant.plan, "value", str(merchant.plan))
    # Цена берётся из настроек один раз на вызов: показанная мерчанту цена
    # и списанная сумма обязаны быть одним и тем же числом.
    price_minor = price_per_invoice_minor()

    state = QuotaState(
        plan=plan,
        free_limit=FREE_INVOICES_PER_MONTH,
        used_this_month=used,
        balance_minor=balance,
        price_per_invoice_minor=price_minor,
    )

    # Приостановка проверяется ПЕРВОЙ: она останавливает работу независимо
    # от того, есть ли на балансе деньги. Проверка после расчёта квоты
    # пропустила бы приостановленного мерчанта с положительным балансом.
    if merchant.status is not MerchantStatus.ACTIVE:
        return replace(
            state,
            blocked=True,
            reason=_stored("billing.reason.suspended", merchant),
        )

    # Пока бесплатные не кончились, баланс не важен: блокировать нечего.
    if used < FREE_INVOICES_PER_MONTH:
        return state
    if balance >= price_minor:
        return state

    last_at = await _last_movement_at(session, merchant.id)
    if last_at is None:
        # Ни одного списания: бесплатные кончились, а платных инвойсов
        # не было вовсе. Грейс здесь нечего отсчитывать — он для тех,
        # кто платил и исчерпал.
        return replace(
            state,
            blocked=True,
            reason=_stored("billing.reason.free_used", merchant),
        )

    if last_at.tzinfo is None:
        last_at = last_at.replace(tzinfo=timezone.utc)
    until = last_at + timedelta(days=GRACE_DAYS)
    if current >= until:
        return replace(
            state,
            blocked=True,
            reason=_stored("billing.reason.balance_expired", merchant),
        )
    return replace(state, grace_until=until)


async def ensure_can_create(
    session: AsyncSession, merchant: Merchant, *, now: datetime | None = None
) -> QuotaState:
    """Проверить, можно ли выставлять счёт. Иначе — понятная причина.

    Отказ приходит ДО создания счёта: выставить счёт и потом отказать значило
    бы занять адрес и сумму впустую.
    """
    state = await quota_state(session, merchant, now=now)
    if state.blocked:
        raise BillingError(
                    t("err.billing.blocked", reason=state.reason)
                )
    return state


async def charge_for_invoice(
    session: AsyncSession,
    merchant: Merchant,
    invoice: Invoice,
    *,
    now: datetime | None = None,
) -> LedgerEntry | None:
    """Списать стоимость счёта, если бесплатные в этом месяце кончились.

    Возвращает движение баланса или None, если счёт попал в бесплатные.
    Списание идёт с отрицательной суммой: знак несёт само движение, и
    «сложить всё» остаётся верным способом узнать баланс.
    """
    state = await quota_state(session, merchant, now=now)
    # Счёт уже создан, поэтому в подсчёте он учтён: бесплатным он был, если
    # использованных не больше лимита.
    if state.used_this_month <= state.free_limit:
        return None

    entry = LedgerEntry(
        merchant_id=merchant.id,
        kind=LedgerKind.CHARGE,
        amount_minor=-price_per_invoice_minor(),
        currency=CURRENCY,
        # Знаковость обязана лежать рядом с суммой: без неё 5000000 читается
        # как пять миллионов, а не как 5 USDT.
        decimals=DECIMALS,
        ref_invoice_id=invoice.id,
        description=_stored("ledger.charge", merchant, invoice=invoice.public_id),
    )
    session.add(entry)
    await session.flush()
    return entry


async def grant_package(
    session: AsyncSession,
    merchant: Merchant,
    package: Package,
    *,
    description: str,
    ref_invoice_id: int | None = None,
    external_ref: str | None = None,
) -> LedgerEntry:
    """Начислить пакет инвойсов на баланс.

    Начисление — это движение баланса, а не отдельное поле «сколько инвойсов
    осталось»: инвойсы и деньги не одно и то же, но баланс у них общий, и
    считать его надо в одном месте.

    `external_ref` — ссылка на внешний платёж. По ней стоит уникальный индекс,
    поэтому повторное начисление ловит база, а не проверка перед вставкой.
    """
    entry = LedgerEntry(
        merchant_id=merchant.id,
        kind=LedgerKind.TOPUP,
        amount_minor=package.price_minor,
        currency=CURRENCY,
        decimals=DECIMALS,
        ref_invoice_id=ref_invoice_id,
        external_ref=external_ref,
        description=_stored(
            "ledger.package",
            merchant,
            title=package_title(package.id, package.title),
            invoices=package.invoices,
            note=description,
        ),
    )
    session.add(entry)
    await session.flush()
    logger.info(
        "мерчанту %s начислен пакет %s на %s",
        merchant.id,
        package.id,
        package.price_minor,
    )
    return entry


async def grant_by_stars(
    session: AsyncSession,
    merchant: Merchant,
    package: Package,
    *,
    charge_id: str,
    paid_stars: int,
    currency: str,
) -> LedgerEntry:
    """Начислить пакет, оплаченный звёздами Telegram. Ровно один раз.

    ЦЕНА ПРОВЕРЯЕТСЯ ПО ФАКТУ ОПЛАТЫ, а не берётся на веру. `successful_payment`
    сообщает, сколько звёзд реально уплачено, и `payload` при этом приходит
    от клиента. Если платежа не сверить с ценой пакета, то любой платёж
    с подходящим payload — включая платёж на одну звезду — начислит пакет
    целиком. Проверка стоит две строки и закрывает целый класс таких ошибок.

    ЗАЧЕМ БЛОКИРОВКА МЕРЧАНТА. Telegram доставляет `successful_payment`
    повторно, если не получил подтверждения, и два одновременных начисления
    удвоили бы пакет. Блокируем строку мерчанта: вторая попытка дождётся
    первой и увидит уже созданное движение.

    ИДЕМПОТЕНТНОСТЬ ДЕРЖИТ БАЗА. Номер платежа записывается во внешнюю ссылку
    движения, а по ней есть уникальный индекс. Раньше повтор искался по метке
    внутри описания — это работало, но проверкой, а не ограничением, и метку
    можно было случайно воспроизвести в другом описании.
    """
    if currency != STARS_CURRENCY:
        raise BillingError(t("err.billing.not_stars", currency=currency))
    if paid_stars != package.stars:
        raise BillingError(
                    t("err.billing.amount_mismatch", paid=paid_stars, expected=package.stars)
                )

    await session.execute(
        select(Merchant.id).where(Merchant.id == merchant.id).with_for_update()
    )
    reference = f"stars:{charge_id}"
    try:
        # Точка сохранения, а не откат всей транзакции: полный откат сделал бы
        # негодными уже загруженные объекты (мерчанта, например), и следующее
        # обращение к ним упало бы вместо понятного отказа. Уникальный индекс
        # по внешней ссылке ловит и повтор для этого же мерчанта, и попытку
        # зачесть один платёж дважды разным мерчантам.
        async with session.begin_nested():
            return await grant_package(
                session,
                merchant,
                package,
                description=_stored(
                    "ledger.stars",
                    merchant,
                    reference=reference,
                    title=package_title(package.id, package.title),
                ),
                external_ref=reference,
            )
    except IntegrityError as exc:
        raise AlreadyGrantedError() from exc


# --- Пополнение криптой ------------------------------------------------------


async def service_merchant(session: AsyncSession, settings=None) -> Merchant:  # noqa: ANN001
    """Служебный мерчант, на чьи кошельки приходят деньги за пакеты."""
    merchant = await session.scalar(
        select(Merchant).where(Merchant.telegram_id == SERVICE_TELEGRAM_ID)
    )
    if merchant is not None:
        return merchant
    merchant = Merchant(
        telegram_id=SERVICE_TELEGRAM_ID,
        title=SERVICE_TITLE,
        plan=Plan.FREE,
        status=MerchantStatus.ACTIVE,
    )
    session.add(merchant)
    await session.flush()
    return merchant


async def ensure_service_wallet(
    session: AsyncSession, *, network: str, address: str
) -> tuple[Wallet, bool]:
    """Завести (или вернуть) наш кошелёк приёма в сети.

    НАШИ АДРЕСА ЖИВУТ В ПАНЕЛИ, А НЕ В ПЕРЕМЕННОЙ ОКРУЖЕНИЯ. Раньше адреса
    приёма оплаты задавались настройкой `INVORA_COMPANY_WALLETS`, и это было
    ДУБЛИРОВАНИЕМ: в пульте есть раздел «Наши адреса», где владелец и так
    перечисляет свои кошельки — с проверкой формата, подписью и балансами.
    Два списка неизбежно расходятся, а расхождение здесь означает, что счёт
    за пакет выставлен на адрес, которого владелец не ждёт.

    Теперь источник один: адрес, помеченный в пульте как «наш», сразу
    становится кошельком приёма, и оплата пакета криптой предлагается ровно
    в тех сетях, где такой адрес есть.

    Повторное добавление того же адреса — не ошибка: возвращается прежний
    кошелёк (и признак «создан сейчас», как у `create_invoice`), а отключённый
    снова включается.
    """
    from invora.chains import normalize_address

    normalized = normalize_address(network, address)
    merchant = await service_merchant(session)
    asset = get_asset(network, "USDT")
    wallet = await session.scalar(
        select(Wallet).where(
            Wallet.merchant_id == merchant.id,
            Wallet.network == network,
            Wallet.address_norm == normalized,
        )
    )
    if wallet is not None:
        wallet.is_active = True
        await session.flush()
        return wallet, False
    wallet = Wallet(
        merchant_id=merchant.id,
        network=network,
        asset=asset.symbol,
        address=address,
        address_norm=normalized,
    )
    session.add(wallet)
    await session.flush()
    logger.info("наш кошелёк приёма в сети %s добавлен", network)
    return wallet, True


async def service_wallets(session: AsyncSession) -> list[Wallet]:
    """Наши кошельки приёма: из них выбирается сеть для счёта за пакет.

    Список читается из базы, а не из настроек: единственный источник правды —
    раздел «Наши адреса» в пульте. Пустой список означает, что оплату криптой
    предлагать нельзя, и это честное состояние: счёт было бы не на что выставить.
    """
    merchant = await service_merchant(session)
    return list(
        (
            await session.execute(
                select(Wallet)
                .where(Wallet.merchant_id == merchant.id, Wallet.is_active.is_(True))
                .order_by(Wallet.id)
            )
        )
        .scalars()
        .all()
    )


async def service_wallet(session: AsyncSession, network: str) -> Wallet | None:
    """Наш кошелёк приёма в сети. None — адреса в этой сети нет."""
    merchant = await service_merchant(session)
    return await session.scalar(
        select(Wallet).where(
            Wallet.merchant_id == merchant.id,
            Wallet.network == network,
            Wallet.is_active.is_(True),
        )
    )


def topup_key(merchant_id: int, package_id: str, *, nonce: str = "") -> str:
    """Ключ идемпотентности счёта на пополнение.

    В ключе зашито, кто и что покупает: во-первых, повторное нажатие вернёт тот
    же счёт, а не создаст второй; во-вторых, по ключу видно, чей это платёж,
    и не нужна отдельная таблица заказов.

    `nonce` нужен, когда прежний счёт уже непригоден: ключ должен стать другим,
    иначе `create_invoice` вернёт истёкший счёт вместо нового.
    """
    tail = f":{nonce}" if nonce else ""
    return f"topup:{merchant_id}:{package_id}{tail}"


def price_raw_for(package: Package, asset) -> int:  # noqa: ANN001 — Asset из core.money
    """Цена пакета в младших единицах указанного актива.

    Цены заданы в USDT с шестью знаками. Если актив платежа имеет другую
    знаковость (у USDT в BSC их восемнадцать), прямая подстановка ошиблась бы
    на порядок: 5 USDT превратились бы в 0.000000000005. Пересчёт здесь — смена
    масштаба одной и той же валюты, а не пересчёт по курсу: пакет продаётся
    за USDT, и в какой бы сети он ни оплачивался, это тот же USDT.
    """
    if asset.decimals == DECIMALS:
        return package.price_minor
    if asset.decimals > DECIMALS:
        return package.price_minor * 10 ** (asset.decimals - DECIMALS)
    # У актива меньше знаков, чем у цены. Округлять вниз нельзя: тогда
    # покупатель платил бы меньше объявленного. Округляем вверх — на младшую
    # единицу, и это видно в счёте.
    step = 10 ** (DECIMALS - asset.decimals)
    return -(-package.price_minor // step)


async def create_topup_invoice(
    session: AsyncSession,
    merchant: Merchant,
    package: Package,
    *,
    network: str = "tron",
    ttl_seconds: int = 3600,
):
    """Выставить счёт на оплату пакета криптой.

    Счёт выставляется на СЛУЖЕБНОГО мерчанта — на наши адреса, — а покупатель
    зашит в ключ идемпотентности. Так платёж на наш адрес проходит тот же путь,
    что и платёж клиента: сопоставление, подтверждения, вебхук. Отдельного
    механизма для «наших» денег не появляется.
    """
    # Импорт внутри функции, а не на уровне модуля: `services.invoices` сам
    # импортирует биллинг (списание идёт при создании счёта), и модульный
    # импорт в обратную сторону замкнул бы круг. По той же причине здесь
    # и сверка кошельков: `services.vault` тоже импортирует биллинг.
    from invora.services.invoices import INVOICE_SOURCE_TOPUP, create_invoice
    from invora.services.vault import sync_service_wallets

    # Адрес мог быть добавлен в пульт раньше, чем появилась связь «наш адрес =
    # адрес приёма»: без сверки счёт за пакет выставить было бы не на что,
    # и мерчант увидел бы «оплата криптой не настроена» без причины.
    await sync_service_wallets(session)
    wallet = await service_wallet(session, network)
    if wallet is None:
        raise BillingError(
                    t("err.billing.crypto_not_configured", network=network)
                )
    asset = get_asset(network, "USDT")
    # Цена пакета задана в USDT с шестью знаками, а платёж может идти
    # в активе с другой знаковостью: у USDT в BSC их восемнадцать. Прямая
    # подстановка цены как «сырых единиц» ошиблась бы в 10^12 — и счёт
    # выставился бы на копейки. Пока это разные USDT, пересчёт — смена
    # масштаба, а не курса.
    amount_raw = price_raw_for(package, asset)
    invoice, _allocation, created = await create_invoice(
        session,
        merchant=await service_merchant(session),
        wallet=wallet,
        asset=asset,
        amount_base_raw=amount_raw,
        confirmations_required=1,
        ttl_seconds=ttl_seconds,
        tolerance_bps=100,
        idempotency_key=topup_key(merchant.id, package.id),
        source=INVOICE_SOURCE_TOPUP,
    )
    if invoice.status not in _ACTIVE_TOPUP_STATUSES:
        # Счёт, по которому уже нельзя заплатить (истёк или отменён),
        # возвращён быть не должен: показать его как действующий значит
        # предложить покупателю заплатить в никуда — такой платёж не
        # сопоставится, и пакет начислить будет не по чему.
        invoice, _allocation, created = await create_invoice(
            session,
            merchant=await service_merchant(session),
            wallet=wallet,
            asset=asset,
            amount_base_raw=amount_raw,
            confirmations_required=1,
            ttl_seconds=ttl_seconds,
            tolerance_bps=100,
            idempotency_key=topup_key(
                merchant.id, package.id, nonce=secrets.token_hex(4)
            ),
            source=INVOICE_SOURCE_TOPUP,
        )
    return invoice, created


async def package_from_topup_key(key: str | None) -> tuple[int, Package] | None:
    """Разобрать ключ счёта на пополнение: (кто платит, что покупает).

    Ключ может нести добавочный хвост (`topup:<мерчант>:<пакет>:<метка>`):
    он нужен, когда прежний счёт истёк и выставлен новый. Хвост на разбор
    не влияет — важно только, кто и что покупает.
    """
    if not key or not key.startswith("topup:"):
        return None
    parts = key.split(":")
    if len(parts) < 3:
        return None
    try:
        merchant_id = int(parts[1])
    except ValueError:
        return None
    package = find_package(parts[2])
    if package is None:
        return None
    return merchant_id, package


async def grant_paid_topups(
    session: AsyncSession, *, limit: int = 20
) -> list[LedgerEntry]:
    """Начислить пакеты по уже оплаченным счетам на пополнение.

    ЗАЧЕМ ЭТО ЗДЕСЬ. Раньше пакет начислялся только по кнопке «я оплатил —
    проверить». Мерчант, который перевёл деньги и закрыл бота, оставался
    с оплаченным счётом и без пакета: деньги на нашем кошельке, пакет
    не начислен, и узнать об этом неоткуда. Теперь оплаченные счета
    подбираются сами, а кнопка осталась как быстрый способ проверить.

    Функция идемпотентна: счёт, по которому начисление уже есть, пропускается,
    поэтому её можно звать в каждом проходе воркера.
    """
    rows = (
        await session.execute(
            select(Invoice)
            .where(
                Invoice.idempotency_key.like("topup:%"),
                Invoice.status == InvoiceStatus.PAID,
            )
            .order_by(Invoice.id)
            .limit(limit)
        )
    ).scalars()

    granted: list[LedgerEntry] = []
    for invoice in rows:
        parsed = await package_from_topup_key(invoice.idempotency_key)
        if parsed is None:
            continue
        buyer_id, package = parsed
        buyer = await session.get(Merchant, buyer_id)
        if buyer is None:
            logger.warning(
                "счёт на пополнение %s ссылается на несуществующего мерчанта %s",
                invoice.public_id,
                buyer_id,
            )
            continue
        already = await session.scalar(
            select(LedgerEntry.id).where(
                LedgerEntry.merchant_id == buyer_id,
                LedgerEntry.ref_invoice_id == invoice.id,
                LedgerEntry.kind == LedgerKind.TOPUP,
            )
        )
        if already is not None:
            continue
        expected = price_raw_for(package, _asset_of_invoice(invoice))
        if invoice.received_raw < expected:
            # Недоплата: начислять полный пакет нельзя. Это видно в логе,
            # и разбирается руками — молча выдать пакет за неполную оплату
            # значило бы подарить его.
            logger.warning(
                "счёт на пополнение %s оплачен не полностью: %s из %s, пакет не начислен",
                invoice.public_id,
                invoice.received_raw,
                expected,
            )
            continue
        granted.append(
            await grant_package(
                session,
                buyer,
                package,
                description=_stored(
                    "ledger.topup", buyer, invoice=invoice.public_id
                ),
                ref_invoice_id=invoice.id,
            )
        )
        logger.info(
            "пакет %s начислен мерчанту %s по счёту %s",
            package.id,
            buyer_id,
            invoice.public_id,
        )
    return granted


async def confirm_topup(
    session: AsyncSession, merchant: Merchant, package: Package
) -> LedgerEntry:
    """Начислить пакет по оплаченному счёту. Ровно один раз.

    Оплаченный счёт берётся под блокировку строки: две одновременные проверки
    иначе обе увидели бы «движения ещё нет» и начислили пакет дважды. Блокировка
    заставляет вторую дождаться первой и увидеть уже созданное движение.

    СУММА ПРОВЕРЯЕТСЯ, а не берётся из состояния счёта. Достаточно одного
    активного счёта и допуска на недоплату, чтобы счёт за пакет за 50 USDT
    закрылся переводом на копейки — и полный пакет был бы начислен. Поэтому
    начисляем только тогда, когда получено не меньше цены пакета.
    """
    invoice = await session.scalar(
        select(Invoice)
        .where(
            Invoice.idempotency_key.like(topup_key(merchant.id, package.id) + "%"),
            Invoice.status == InvoiceStatus.PAID,
        )
        .order_by(Invoice.id.desc())
        .with_for_update()
    )
    if invoice is None:
        raise BillingError(t("err.billing.not_confirmed"))

    expected = price_raw_for(package, _asset_of_invoice(invoice))
    if invoice.received_raw < expected:
        raise BillingError(
                    t(
                        "err.billing.received_mismatch",
                        received=invoice.received_raw,
                        expected=expected,
                    )
                )

    already = await session.scalar(
        select(LedgerEntry.id).where(
            LedgerEntry.merchant_id == merchant.id,
            LedgerEntry.ref_invoice_id == invoice.id,
            LedgerEntry.kind == LedgerKind.TOPUP,
        )
    )
    if already is not None:
        raise AlreadyGrantedError(t("err.billing.already_granted"))

    return await grant_package(
        session,
        merchant,
        package,
        description=_stored("ledger.topup", merchant, invoice=invoice.public_id),
        ref_invoice_id=invoice.id,
    )


def _stored(key: str, merchant: Merchant, **values: object) -> str:
    """Текст, который ложится в базу и показывается потом.

    Язык берётся у мерчанта, а если у него ещё ничего не запомнено — язык
    того, кто действует сейчас (в апдейте это язык клиента). Иначе запись,
    сделанная воркером, осталась бы на языке запуска процесса и показалась
    мерчанту не на его языке — а исправить это потом нельзя, текст уже
    сохранён.
    """
    with language(recipient(merchant.language)):
        return t(key, **values)


def _asset_of_invoice(invoice: Invoice):  # noqa: ANN202 — Asset из core.money
    """Актив счёта по его же полям: сеть и символ."""
    return get_asset(invoice.network, invoice.asset)
