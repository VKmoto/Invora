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
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from invora.core.assets import get_asset
from invora.core.tariffs import (
    CURRENCY,
    FREE_INVOICES_PER_MONTH,
    GRACE_DAYS,
    PRICE_PER_INVOICE_MINOR,
    Package,
    find_package,
)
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
    """Когда баланс менялся в последний раз."""
    return await session.scalar(
        select(func.max(LedgerEntry.created_at)).where(
            LedgerEntry.merchant_id == merchant_id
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

    state = QuotaState(
        plan=plan,
        free_limit=FREE_INVOICES_PER_MONTH,
        used_this_month=used,
        balance_minor=balance,
        price_per_invoice_minor=PRICE_PER_INVOICE_MINOR,
    )

    # Приостановка проверяется ПЕРВОЙ: она останавливает работу независимо
    # от того, есть ли на балансе деньги. Проверка после расчёта квоты
    # пропустила бы приостановленного мерчанта с положительным балансом.
    if merchant.status is not MerchantStatus.ACTIVE:
        return replace(state, blocked=True, reason="аккаунт приостановлен")

    # Пока бесплатные не кончились, баланс не важен: блокировать нечего.
    if used < FREE_INVOICES_PER_MONTH:
        return state
    if balance >= PRICE_PER_INVOICE_MINOR:
        return state

    last_at = await _last_movement_at(session, merchant.id)
    if last_at is None:
        # Ни одного движения: бесплатные кончились, пополнений не было.
        # Грейс здесь нечего отсчитывать — он для тех, кто платил и исчерпал.
        return replace(
            state, blocked=True, reason="бесплатные инвойсы исчерпаны"
        )

    if last_at.tzinfo is None:
        last_at = last_at.replace(tzinfo=timezone.utc)
    until = last_at + timedelta(days=GRACE_DAYS)
    if current >= until:
        return replace(
            state, blocked=True, reason="баланс исчерпан, срок пополнения вышел"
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
            f"выставить счёт нельзя: {state.reason}. "
            f"Пополните баланс — раздел «Тариф и баланс»."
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
        amount_minor=-PRICE_PER_INVOICE_MINOR,
        currency=CURRENCY,
        ref_invoice_id=invoice.id,
        description=f"счёт {invoice.public_id}",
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
) -> LedgerEntry:
    """Начислить пакет инвойсов на баланс.

    Начисление — это движение баланса, а не отдельное поле «сколько инвойсов
    осталось»: инвойсы и деньги не одно и то же, но баланс у них общий, и
    считать его надо в одном месте.
    """
    entry = LedgerEntry(
        merchant_id=merchant.id,
        kind=LedgerKind.TOPUP,
        amount_minor=package.price_minor,
        currency=CURRENCY,
        ref_invoice_id=ref_invoice_id,
        description=f"пакет «{package.title}» ({package.invoices} инвойсов): {description}",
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
) -> LedgerEntry:
    """Начислить пакет, оплаченный звёздами Telegram. Ровно один раз.

    ЗАЧЕМ БЛОКИРОВКА МЕРЧАНТА. Telegram доставляет `successful_payment`
    повторно, если не получил подтверждения, и два одновременных начисления
    удвоили бы пакет. Блокируем строку мерчанта: вторая попытка дождётся
    первой и увидит уже созданное движение. Отдельная таблица плановых
    платежей была бы вернее, но её пришлось бы вводить миграцией, а
    блокировка даёт то же свойство на уже существующих таблицах.

    Ключ в описании начинается с `stars:<номер> ` — с двоеточием и пробелом.
    Искать надо ВХОЖДЕНИЕ, а не начало строки: `grant_package` дописывает
    движение своим описанием, и метка оказывается внутри. Двоеточие и пробел
    делают поиск однозначным: «stars:123 » не встречается в «stars:9123 »
    и не встречается в «stars:1234 ».
    """
    await session.execute(
        select(Merchant.id).where(Merchant.id == merchant.id).with_for_update()
    )
    marker = f"stars:{charge_id} "
    existing = await session.scalar(
        select(LedgerEntry.id).where(
            LedgerEntry.merchant_id == merchant.id,
            LedgerEntry.kind == LedgerKind.TOPUP,
            LedgerEntry.description.like(f"%{marker}%"),
        )
    )
    if existing is not None:
        raise BillingError("этот платёж уже начислен")

    return await grant_package(
        session,
        merchant,
        package,
        description=f"{marker}пакет «{package.title}»",
    )


# --- Пополнение криптой ------------------------------------------------------


async def service_merchant(session: AsyncSession, settings) -> Merchant:  # noqa: ANN001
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


async def service_wallet(
    session: AsyncSession, settings, network: str  # noqa: ANN001
) -> Wallet | None:
    """Кошелёк служебного мерчанта в сети. None — сеть не настроена."""
    from invora.chains import normalize_address

    address = settings.company_wallet_map.get(network)
    if not address:
        return None
    merchant = await service_merchant(session, settings)
    try:
        normalized = normalize_address(network, address)
    except Exception as exc:  # noqa: BLE001 — адрес задан неверно, это настройка
        logger.error("наш адрес в сети %s не разобран: %s", network, exc)
        return None
    wallet = await session.scalar(
        select(Wallet).where(
            Wallet.merchant_id == merchant.id,
            Wallet.network == network,
            Wallet.address_norm == normalized,
        )
    )
    if wallet is not None:
        return wallet
    asset = get_asset(network, "USDT")
    wallet = Wallet(
        merchant_id=merchant.id,
        network=network,
        asset=asset.symbol,
        address=address,
        address_norm=normalized,
    )
    session.add(wallet)
    await session.flush()
    return wallet


def topup_key(merchant_id: int, package_id: str) -> str:
    """Ключ идемпотентности счёта на пополнение.

    В ключе зашито, кто и что покупает: во-первых, повторное нажатие вернёт тот
    же счёт, а не создаст второй; во-вторых, по ключу видно, чей это платёж,
    и не нужна отдельная таблица заказов.
    """
    return f"topup:{merchant_id}:{package_id}"


async def create_topup_invoice(
    session: AsyncSession,
    settings,  # noqa: ANN001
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
    from invora.services.invoices import create_invoice

    wallet = await service_wallet(session, settings, network)
    if wallet is None:
        raise BillingError(
            f"оплата криптой в сети {network} не настроена: "
            "владельцу сервиса нужно задать наши адреса приёма"
        )
    asset = get_asset(network, "USDT")
    invoice, _allocation, created = await create_invoice(
        session,
        merchant=await service_merchant(session, settings),
        wallet=wallet,
        asset=asset,
        amount_base_raw=package.price_minor,
        confirmations_required=1,
        ttl_seconds=ttl_seconds,
        tolerance_bps=100,
        idempotency_key=topup_key(merchant.id, package.id),
    )
    return invoice, created


async def package_from_topup_key(key: str | None) -> tuple[int, Package] | None:
    """Разобрать ключ счёта на пополнение: (кто платит, что покупает)."""
    if not key or not key.startswith("topup:"):
        return None
    parts = key.split(":")
    if len(parts) != 3:
        return None
    try:
        merchant_id = int(parts[1])
    except ValueError:
        return None
    package = find_package(parts[2])
    if package is None:
        return None
    return merchant_id, package


async def confirm_topup(
    session: AsyncSession, merchant: Merchant, package: Package
) -> LedgerEntry:
    """Начислить пакет по оплаченному счёту. Ровно один раз.

    Оплаченный счёт берётся под блокировку строки: две одновременные проверки
    иначе обе увидели бы «движения ещё нет» и начислили пакет дважды. Блокировка
    заставляет вторую дождаться первой и увидеть уже созданное движение.
    """
    invoice = await session.scalar(
        select(Invoice)
        .where(
            Invoice.idempotency_key == topup_key(merchant.id, package.id),
            Invoice.status == InvoiceStatus.PAID,
        )
        .with_for_update()
    )
    if invoice is None:
        raise BillingError("оплата ещё не подтверждена")

    already = await session.scalar(
        select(LedgerEntry.id).where(
            LedgerEntry.merchant_id == merchant.id,
            LedgerEntry.ref_invoice_id == invoice.id,
            LedgerEntry.kind == LedgerKind.TOPUP,
        )
    )
    if already is not None:
        raise BillingError("пакет по этому платежу уже начислен")

    return await grant_package(
        session,
        merchant,
        package,
        description=f"оплата по счёту {invoice.public_id}",
        ref_invoice_id=invoice.id,
    )
