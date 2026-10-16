"""Создание инвойсов и переходы состояний.

Здесь сходятся три инварианта:
  * сумма на кошельке уникальна, пока инвойс активен (атрибуция платежа);
  * повторный запрос с тем же Idempotency-Key не создаёт второй инвойс;
  * гонка двух одновременных созданий не должна выдать одинаковую сумму.

Последнее закрывается не блокировкой, а уникальным частичным индексом:
при конфликте ловим IntegrityError и подбираем следующий свободный хвост.
Так схема работает и на PostgreSQL, и на SQLite без ветвлений по диалекту.
"""

from __future__ import annotations

import logging
import secrets
from datetime import datetime, timedelta, timezone

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from invora.attribution.amount import AmountAttributionStrategy
from invora.attribution.base import Allocation, AttributionError, AttributionStrategy
from invora.core.money import Asset
from invora.db.models import (
    ACTIVE_INVOICE_STATUSES,
    Invoice,
    InvoiceEvent,
    InvoiceStatus,
    Merchant,
    Wallet,
    WalletMode,
)
from invora.services import billing
from invora.services.billing import SERVICE_TELEGRAM_ID

logger = logging.getLogger(__name__)

#: Откуда пришёл счёт. Значения короткие: строковая колонка в базе, а не
#: отдельный тип, и это осознанно — новый источник не должен требовать
#: миграции ради одного значения.
INVOICE_SOURCE_API = "api"
INVOICE_SOURCE_BOT = "bot"
INVOICE_SOURCE_BOT_TEST = "bot_test"
INVOICE_SOURCE_TOPUP = "topup"

#: Сколько раз переподбирать сумму при конфликте уникального индекса.
MAX_ALLOCATION_ATTEMPTS = 8

#: Статусы, из которых счёт можно отменить.
#:
#: Только `pending`. Как только по счёту видны деньги (`partial`, `confirming`),
#: отмена разорвала бы связь между переводом и заказом. Оплаченный счёт
#: отменять тем более нельзя: деньги уже у получателя.
CANCELLABLE_STATUSES = (InvoiceStatus.PENDING,)


class InvoiceError(Exception):
    """Переход невозможен, причина понятна пользователю."""


TRON_DEFAULT_CONFIRMATIONS = 19


def confirmations_for(settings, asset) -> int:  # noqa: ANN001 — Asset из core.money
    """Сколько подтверждений требовать для этой сети.

    Единицы у сетей РАЗНЫЕ, и брать число из чужой сети нельзя: у Tron и BSC
    это блоки (примерно по 3 секунды), у TON — секунды времени мастерчейн-блока,
    у Solana — слоты (около 400 мс). Одно и то же «19» означает здесь минуту,
    там девятнадцать секунд, а в Solana — восемь.

    Живёт в сервисном слое, а не в API: счета выставляются и через API,
    и из бота (кнопкой «создать счёт»), и глубина подтверждений у них обязана
    быть одной и той же. Раньше функция была только в API, и второй вход
    пришлось бы писать её заново.
    """
    if asset.network == "tron":
        return settings.tron_confirmations
    if asset.network == "bsc":
        return settings.bsc_confirmations
    if asset.network == "ton":
        return settings.ton_confirmations_seconds
    if asset.network == "solana":
        return settings.solana_confirmations
    return TRON_DEFAULT_CONFIRMATIONS



def strategy_for(wallet: Wallet) -> AttributionStrategy:
    """Выбрать стратегию атрибуции по режиму кошелька."""
    if wallet.mode is WalletMode.AMOUNT:
        return AmountAttributionStrategy()
    if wallet.mode is WalletMode.HD:
        raise AttributionError(
            "HD-деривация ещё не реализована. Переключите кошелёк в режим amount "
            "или добавьте стратегию в invora/attribution."
        )
    raise AttributionError(f"неизвестный режим кошелька: {wallet.mode}")


async def active_amounts(session: AsyncSession, wallet_id: int) -> set[int]:
    """Суммы, занятые активными инвойсами на этом кошельке.

    Именно этот набор делает хвост «занятым» и защищает от выдачи
    одинаковой суммы двум инвойсам.
    """
    result = await session.execute(
        select(Invoice.amount_raw).where(
            Invoice.wallet_id == wallet_id,
            Invoice.status.in_(ACTIVE_INVOICE_STATUSES),
        )
    )
    return {row[0] for row in result.all()}


async def find_by_idempotency_key(
    session: AsyncSession, merchant_id: int, idempotency_key: str
) -> Invoice | None:
    result = await session.execute(
        select(Invoice).where(
            Invoice.merchant_id == merchant_id,
            Invoice.idempotency_key == idempotency_key,
        )
    )
    return result.scalar_one_or_none()


async def transition(
    session: AsyncSession,
    invoice: Invoice,
    to_status: InvoiceStatus,
    reason: str | None = None,
) -> Invoice:
    """Сменить статус инвойса и записать переход в аудит.

    Без журнала переходов разбор инцидента «почему инвойс не закрылся»
    превращается в гадание.
    """
    from_status = invoice.status
    if from_status == to_status:
        return invoice
    invoice.status = to_status
    session.add(
        InvoiceEvent(
            invoice_id=invoice.id,
            from_status=from_status.value if hasattr(from_status, "value") else str(from_status),
            to_status=to_status.value,
            reason=reason,
        )
    )
    return invoice


async def create_invoice(
    session: AsyncSession,
    *,
    merchant: Merchant,
    wallet: Wallet,
    asset: Asset,
    amount_base_raw: int,
    confirmations_required: int,
    ttl_seconds: int,
    tolerance_bps: int,
    currency_fiat: str | None = None,
    amount_fiat: int | None = None,
    idempotency_key: str | None = None,
    source: str = INVOICE_SOURCE_API,
    now: datetime | None = None,
) -> tuple[Invoice, Allocation, bool]:
    """Создать инвойс.

    Возвращает (инвойс, выделение, created). `created=False` означает, что
    сработала идемпотентность и вернулся ранее созданный инвойс.

    `source` — откуда счёт пришёл. По умолчанию API: это основной путь,
    и остальные входы называют себя явно.
    """
    if idempotency_key:
        existing = await find_by_idempotency_key(session, merchant.id, idempotency_key)
        if existing is not None:
            return (
                existing,
                Allocation(
                    address=wallet.address,
                    amount_raw=existing.amount_raw,
                    amount_base_raw=existing.amount_base_raw,
                    tail=existing.tail,
                    mode=wallet.mode,
                ),
                False,
            )

    strategy = strategy_for(wallet)
    current = now or datetime.now(timezone.utc)
    last_error: Exception | None = None

    # Тариф проверяется ДО подбора суммы: отказ после выделения занял бы
    # свободный хвост и адрес, а счёт всё равно не создался бы.
    #
    # Служебный мерчант (наши собственные счета на пополнение) не тарифицируется:
    # он не клиент, и брать с себя за приём своих же денег бессмысленно.
    billable = merchant.telegram_id != SERVICE_TELEGRAM_ID
    if billable:
        await billing.ensure_can_create(session, merchant, now=current)

    for _ in range(MAX_ALLOCATION_ATTEMPTS):
        taken = await active_amounts(session, wallet.id)
        # Ключ случайный, а не производный от мерчанта: соседние инвойсы не должны
        # получать последовательные хвосты 1, 2, 3 — плательщики их путают.
        allocation = strategy.allocate(
            wallet_address=wallet.address,
            base_raw=amount_base_raw,
            decimals=asset.decimals,
            taken_raw=taken,
            key=secrets.token_urlsafe(12),
        )
        invoice = Invoice(
            merchant_id=merchant.id,
            wallet_id=wallet.id,
            network=asset.network,
            asset=asset.symbol,
            contract=asset.contract,
            decimals=asset.decimals,
            amount_raw=allocation.amount_raw,
            amount_base_raw=allocation.amount_base_raw,
            tail=allocation.tail,
            currency_fiat=currency_fiat,
            amount_fiat=amount_fiat,
            status=InvoiceStatus.PENDING,
            tolerance_bps=tolerance_bps,
            confirmations_required=confirmations_required,
            received_raw=0,
            overpaid_raw=0,
            idempotency_key=idempotency_key,
            source=source,
            expires_at=current + timedelta(seconds=ttl_seconds),
        )
        try:
            # SAVEPOINT: конфликт уникального индекса не должен убивать
            # внешнюю транзакцию и всю работу воркера.
            async with session.begin_nested():
                session.add(invoice)
                await session.flush()
        except IntegrityError as exc:
            # Конфликт мог быть не «сумма занята», а «такой ключ уже есть»:
            # два одновременных нажатия с одним Idempotency-Key. Перед
            # повтором смотрим, не появился ли инвойс с нашим ключом, — иначе
            # мерчант получил бы совет искать свободную сумму там, где нужно
            # просто взять уже созданный счёт.
            if idempotency_key:
                twin = await find_by_idempotency_key(
                    session, merchant.id, idempotency_key
                )
                if twin is not None:
                    return (
                        twin,
                        Allocation(
                            address=wallet.address,
                            amount_raw=twin.amount_raw,
                            amount_base_raw=twin.amount_base_raw,
                            tail=twin.tail,
                            mode=wallet.mode,
                        ),
                        False,
                    )
            last_error = exc
            continue
        await session.flush()
        session.add(
            InvoiceEvent(
                invoice_id=invoice.id,
                from_status=None,
                to_status=InvoiceStatus.PENDING.value,
                reason="создан",
            )
        )
        await session.flush()
        if billable:
            # Списание здесь, а не в обработчике бота: счета создаются и через
            # API, и через тестовый платёж, и обойти списание с другого входа
            # было бы дырой в тарификации.
            await billing.charge_for_invoice(session, merchant, invoice, now=current)
        return invoice, allocation, True

    raise AttributionError(
        "не удалось подобрать свободную сумму за "
        f"{MAX_ALLOCATION_ATTEMPTS} попыток: слишком много одновременных инвойсов "
        "на одном кошельке"
    ) from last_error


async def manual_invoices_count(session: AsyncSession, merchant_id: int) -> int:
    """Сколько счетов мерчант выставил вручную из меню бота.

    Считаются именно ручные счета (`source = bot`), а не всё подряд: тестовый
    платёж на минимальную сумму и счета из API в этот счётчик не входят —
    иначе ограничение наказывало бы за проверку и за реальную работу.

    Без отдельной таблицы счётчиков: источник счёта и так лежит в строке,
    и второе место для того же числа рано или поздно разошлось бы с первым.
    """
    total = await session.scalar(
        select(func.count(Invoice.id)).where(
            Invoice.merchant_id == merchant_id,
            Invoice.source == INVOICE_SOURCE_BOT,
        )
    )
    return int(total or 0)


async def cancel_invoice(
    session: AsyncSession,
    invoice: Invoice,
    *,
    reason: str = "отменён мерчантом",
) -> Invoice:
    """Отменить счёт: он перестаёт ждать оплату, а занятая сумма освобождается.

    ЗАЧЕМ ОТМЕНА. Хвост суммы уникален, пока счёт активен, и счёт с ошибочной
    суммой занимает его до истечения срока: клиент, обнаруживший ошибку
    в заказе, не может ничем закрыть счёт, который больше не нужен. Отмена
    возвращает сумму и адрес в оборот — `cancelled` не входит в список
    активных статусов, поэтому следующая аллокация эту сумму увидит.

    ГДЕ ГРАНИЦА. Пока по счёту ничего не пришло, отменять безопасно: платить
    по нему никто не собирался. Если деньги уже видны в цепи (`partial`,
    `confirming`), отмена разорвала бы связь между переводом и заказом —
    платёж ушёл бы в «несопоставленные» и разбирался бы руками. Поэтому
    отказ, а не «отменим и посмотрим».

    Повторная отмена — не ошибка: состояние уже достигнуто, и второй запрос
    просто возвращает счёт как есть. Клиент, у которого оборвалась связь
    на ответе, повторит запрос, и получать 409 за собственное же действие
    было бы странно.
    """
    if invoice.status is InvoiceStatus.CANCELLED:
        return invoice
    if invoice.status not in CANCELLABLE_STATUSES:
        raise InvoiceError(
            f"счёт в состоянии {invoice.status.value} отменить нельзя: "
            "по нему уже есть платёж или он закрыт"
        )
    if invoice.received_raw:
        # Страховка на случай расхождения статуса и суммы: статус мог не
        # успеть смениться, а деньги в нём уже учтены.
        raise InvoiceError(
            "по счёту уже получена часть суммы: отмена потеряла бы связь "
            "с платежом, разберите его вручную"
        )
    await transition(session, invoice, InvoiceStatus.CANCELLED, reason=reason)
    logger.info("счёт %s отменён: %s", invoice.public_id, reason)
    return invoice

