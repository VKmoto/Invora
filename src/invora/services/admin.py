"""Сервисы админ-пульта: сводка по сервису, сети, очередь и журнал действий.

Всё, что здесь есть, смотрит СКВОЗЬ мерчантов. Это принципиальное отличие
от `services/merchants.py`: тот работает строго в границах одного владельца,
и его функции получают объект мерчанта. Здесь владелец сервиса, поэтому
границей служит сам факт вызова: эти функции вызываются только из пульта.

ЧТО ЗДЕСЬ НЕ ПОКАЗЫВАЕТСЯ И ПОЧЕМУ. Ни webhook-секреты, ни API-ключи, ни их
хеши. Пульт нужен, чтобы понимать состояние сервиса и управлять им, а не чтобы
читать чужие секреты: у владельца сервиса нет причин знать ключ мерчанта,
а если он понадобится — ключ перевыпускается.

Модели `AuditLog` и `LedgerEntry` существовали в схеме с самого начала, но никем
не использовались: журнал никто не писал, баланс никто не двигал. Здесь они
наконец начинают работать — иначе «кто приостановил мерчанта» восстанавливать
неоткуда, а историю нельзя дописать задним числом.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from invora.i18n import t
from invora.core.moments import format_moment
from invora.db.models import (
    AuditLog,
    ChainCursor,
    DeliveryStatus,
    Invoice,
    InvoiceStatus,
    LedgerEntry,
    LedgerKind,
    Merchant,
    MerchantStatus,
    UnmatchedTransfer,
    Wallet,
    WebhookDelivery,
    utcnow,
)
from invora.core.tariffs import CURRENCY, DECIMALS
from invora.services.billing import SERVICE_TELEGRAM_ID
from invora.services.matching import bind_unmatched_transfer
from invora.services.webhooks import requeue_delivery

#: Сколько мерчантов на страницу списка. Восемь — это две колонки по четыре
#: кнопки: влезает на экран телефона, не превращаясь в список мелких кнопок.
MERCHANTS_PER_PAGE = 8

#: Сколько заявок на модерацию на страницу. Меньше, чем мерчантов, и это
#: не случайность: на каждую заявку приходится ДВЕ кнопки действий, а восемь
#: таких пар превращают экран в россыпь мелких кнопок, где «Одобрить» и
#: «Отклонить» соседнего человека нажимаются по ошибке.
PENDING_PER_PAGE = 5

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class AssetVolume:
    """Оборот по одному активу за период."""

    asset: str
    network: str
    decimals: int
    amount_raw: int
    invoices: int

    def format(self) -> str:
        from invora.core.money import format_raw

        return f"{format_raw(self.amount_raw, self.decimals)} {self.asset}"


@dataclass(frozen=True, slots=True)
class ServiceSummary:
    merchants_total: int = 0
    merchants_active: int = 0
    merchants_suspended: int = 0
    #: Отклонённые отдельно от приостановленных: это не «на паузе», а «не пустили».
    merchants_rejected: int = 0
    wallets_active: int = 0
    invoices_pending: int = 0
    invoices_paid: int = 0
    paid_24h: int = 0
    paid_7d: int = 0
    unmatched_open: int = 0
    deliveries_pending: int = 0
    deliveries_failed: int = 0
    volume_24h: list[AssetVolume] = field(default_factory=list)
    networks: list["NetworkState"] = field(default_factory=list)
    last_actions: list[AuditLog] = field(default_factory=list)


@dataclass(frozen=True, slots=True)
class NetworkState:
    """Состояние чтения одной сети."""

    network: str
    cursor: int
    updated_at: datetime | None


@dataclass(frozen=True, slots=True)
class MerchantRow:
    id: int
    telegram_id: int
    title: str | None
    status: MerchantStatus
    plan: str
    created_at: datetime | None
    wallets: int = 0
    invoices: int = 0
    paid: int = 0
    balance_minor: int = 0


@dataclass(frozen=True, slots=True)
class PendingRow:
    """Заявка на модерацию: кто просится в сервис и что он о себе рассказал.

    Отдельная строка, а не `MerchantRow`: на экране заявок нужны только эти
    поля, а тянуть сюда кошельки, инвойсы и баланс значило бы делать
    на каждую ещё не одобренную заявку десяток запросов, которые некому
    показать.

    САМА ЗАЯВКА ЗДЕСЬ НЕ ДЛЯ КРАСОТЫ. Пока её не было, владелец одобрял
    по номеру и названию, то есть наугад, — ровно то, от чего вводилась
    модерация. Поля необязательные: заявка могла не дойти (старая запись,
    человек отправил только «что продаю»), и экран обязан это показать,
    а не упасть.
    """

    id: int
    telegram_id: int
    title: str | None
    created_at: datetime | None
    what: str | None = None
    link: str | None = None
    flow: str | None = None
    submitted_at: datetime | None = None


@dataclass(frozen=True, slots=True)
class MerchantCard:
    merchant: Merchant
    wallets: list[Wallet]
    invoices_total: int
    invoices_paid: int
    unmatched_open: int
    balance_minor: int
    ledger: list[LedgerEntry]
    last_actions: list[AuditLog]


class AdminError(Exception):
    """Отказ действия в пульте с причиной, понятной человеку."""


@dataclass(frozen=True, slots=True)
class InvoiceRow:
    """Строка списка инвойсов: чей, на сколько и в каком состоянии."""

    id: int
    public_id: str
    merchant_id: int
    merchant_title: str | None
    merchant_telegram_id: int
    network: str
    asset: str
    decimals: int
    amount_raw: int
    received_raw: int
    status: str
    created_at: datetime | None
    paid_at: datetime | None


@dataclass(frozen=True, slots=True)
class UnmatchedRow:
    """Несопоставленный перевод с подсказкой плательщика."""

    id: int
    merchant_id: int
    merchant_title: str | None
    merchant_telegram_id: int
    network: str
    asset: str
    decimals: int
    amount_raw: int
    from_address: str
    tx_hash: str
    block_number: int
    comment: str | None
    created_at: datetime | None


@dataclass(frozen=True, slots=True)
class FailedDelivery:
    id: int
    merchant_id: int
    merchant_title: str | None
    event_type: str
    attempt: int
    status_code: int | None
    error: str | None
    url: str
    next_attempt_at: datetime | None


@dataclass(frozen=True, slots=True)
class QueueState:
    pending: int = 0
    delivered: int = 0
    failed: int = 0
    failed_recent: list[FailedDelivery] = field(default_factory=list)
    oldest_pending_at: datetime | None = None


def _count(column) -> object:  # noqa: ANN001 — внутренний помощник
    return func.count(column)


async def service_summary(session: AsyncSession) -> ServiceSummary:
    """Сводка по всему сервису. Один экран вместо походов по мерчантам."""
    since_24h = utcnow() - timedelta(hours=24)
    since_7d = utcnow() - timedelta(days=7)

    # Служебный мерчант исключается — тем же условием, что и в списке
    # (`merchant_page`). Раньше он исключался только в списке, и экраны
    # противоречили друг другу: сводка говорила «мерчантов 3», а список
    # показывал двух. Замечено на живом пульте: владелец увидел два экрана
    # рядом и справедливо спросил, сколько же мерчантов на самом деле.
    #
    # Считать его клиентом нельзя и по существу: это запись, на чьи кошельки
    # приходят НАШИ деньги за пакеты. В статистике мерчантов она означала бы,
    # что мы считаем собственные доходы оборотом клиента.
    by_status = dict(
        (
            await session.execute(
                select(Merchant.status, _count(Merchant.id))
                .where(Merchant.telegram_id != SERVICE_TELEGRAM_ID)
                .group_by(Merchant.status)
            )
        ).all()
    )

    invoices_by_status = dict(
        (
            await session.execute(
                select(Invoice.status, _count(Invoice.id)).group_by(Invoice.status)
            )
        ).all()
    )

    wallets_active = (
        await session.scalar(
            select(_count(Wallet.id)).where(Wallet.is_active.is_(True))
        )
        or 0
    )

    async def paid_since(moment: datetime) -> int:
        return (
            await session.scalar(
                select(_count(Invoice.id)).where(
                    Invoice.status == InvoiceStatus.PAID, Invoice.paid_at >= moment
                )
            )
            or 0
        )

    unmatched_open = (
        await session.scalar(
            select(_count(UnmatchedTransfer.id)).where(
                UnmatchedTransfer.resolved_invoice_id.is_(None)
            )
        )
        or 0
    )

    deliveries = dict(
        (
            await session.execute(
                select(WebhookDelivery.status, _count(WebhookDelivery.id)).group_by(
                    WebhookDelivery.status
                )
            )
        ).all()
    )

    # Оборот по активам за сутки. Учитываются только ОПЛАЧЕННЫЕ инвойсы:
    # неоплаченный инвойс — это ещё не деньги, и показывать его в обороте
    # значило бы выдавать желаемое за действительное.
    volume_rows = (
        await session.execute(
            select(
                Invoice.asset,
                Invoice.network,
                Invoice.decimals,
                func.sum(Invoice.received_raw),
                _count(Invoice.id),
            )
            .where(Invoice.status == InvoiceStatus.PAID, Invoice.paid_at >= since_24h)
            .group_by(Invoice.asset, Invoice.network, Invoice.decimals)
            .order_by(func.sum(Invoice.received_raw).desc())
        )
    ).all()

    return ServiceSummary(
        merchants_total=sum(by_status.values()),
        merchants_active=by_status.get(MerchantStatus.ACTIVE, 0),
        merchants_suspended=by_status.get(MerchantStatus.SUSPENDED, 0)
        + by_status.get(MerchantStatus.BLOCKED, 0),
        merchants_rejected=by_status.get(MerchantStatus.REJECTED, 0),
        wallets_active=wallets_active,
        invoices_pending=invoices_by_status.get(InvoiceStatus.PENDING, 0)
        + invoices_by_status.get(InvoiceStatus.PARTIAL, 0)
        + invoices_by_status.get(InvoiceStatus.CONFIRMING, 0),
        invoices_paid=invoices_by_status.get(InvoiceStatus.PAID, 0),
        paid_24h=await paid_since(since_24h),
        paid_7d=await paid_since(since_7d),
        unmatched_open=unmatched_open,
        deliveries_pending=deliveries.get(DeliveryStatus.PENDING, 0),
        deliveries_failed=deliveries.get(DeliveryStatus.FAILED, 0),
        volume_24h=[
            AssetVolume(
                asset=asset,
                network=network,
                decimals=decimals or 6,
                amount_raw=int(total or 0),
                invoices=count or 0,
            )
            for asset, network, decimals, total, count in volume_rows
        ],
        networks=await network_states(session),
        last_actions=await recent_actions(session, limit=5),
    )


async def network_states(session: AsyncSession) -> list[NetworkState]:
    """Докуда прочитана каждая сеть.

    Отставание здесь не считается: для него нужна вершина цепи, то есть запрос
    к сети. Это отдельное действие — кнопка «проверить», а не часть сводки,
    иначе каждый показ экрана дёргал бы все сети разом.
    """
    rows = (
        await session.execute(select(ChainCursor).order_by(ChainCursor.network))
    ).scalars()
    return [
        NetworkState(
            network=row.network,
            cursor=row.last_scanned_block,
            updated_at=row.updated_at,
        )
        for row in rows
    ]


async def record_action(
    session: AsyncSession,
    *,
    admin_id: int,
    action: str,
    target: str = "",
    details: str | None = None,
) -> AuditLog:
    """Записать действие владельца сервиса в журнал.

    Пишется ДО или вместе с самим действием, в той же транзакции: если журнал
    отстанет, инцидент будет разбирать не по чему. Поэтому и вызывается
    из каждой функции, меняющей состояние.
    """
    entry = AuditLog(
        actor=f"admin:{admin_id}",
        action=action,
        meta={"target": target, "details": details} if target or details else None,
    )
    session.add(entry)
    await session.flush()
    return entry


async def recent_actions(session: AsyncSession, *, limit: int = 10) -> list[AuditLog]:
    rows = (
        await session.execute(
            select(AuditLog).order_by(AuditLog.created_at.desc(), AuditLog.id.desc()).limit(limit)
        )
    ).scalars()
    return list(rows)


async def merchant_count(session: AsyncSession) -> int:
    return (
        await session.scalar(
            select(_count(Merchant.id)).where(Merchant.telegram_id != SERVICE_TELEGRAM_ID)
        )
        or 0
    )


async def merchant_page(
    session: AsyncSession, *, page: int = 0, per_page: int = MERCHANTS_PER_PAGE
) -> list[MerchantRow]:
    """Страница списка мерчантов с их числами.

    Числа собираются отдельными запросами на страницу, а не по одному
    на мерчанта: иначе список из восьми строк сделал бы два десятка запросов,
    и на удалённой базе это заметно.

    Служебный мерчант — тот, на чьи кошельки приходят НАШИ деньги за пакеты, —
    в список не попадает. Он не клиент, и показывать его как клиента значило бы
    считать собственные доходы оборотом мерчантов.
    """
    offset = max(0, page) * per_page
    merchants = list(
        (
            await session.execute(
                select(Merchant)
                .where(Merchant.telegram_id != SERVICE_TELEGRAM_ID)
                .order_by(Merchant.created_at.desc(), Merchant.id.desc())
                .offset(offset)
                .limit(per_page)
            )
        ).scalars()
    )
    if not merchants:
        return []
    ids = [merchant.id for merchant in merchants]

    wallets = dict(
        (
            await session.execute(
                select(Wallet.merchant_id, _count(Wallet.id))
                .where(Wallet.merchant_id.in_(ids))
                .group_by(Wallet.merchant_id)
            )
        ).all()
    )
    invoices = dict(
        (
            await session.execute(
                select(Invoice.merchant_id, _count(Invoice.id))
                .where(Invoice.merchant_id.in_(ids))
                .group_by(Invoice.merchant_id)
            )
        ).all()
    )
    paid = dict(
        (
            await session.execute(
                select(Invoice.merchant_id, _count(Invoice.id))
                .where(Invoice.merchant_id.in_(ids), Invoice.status == InvoiceStatus.PAID)
                .group_by(Invoice.merchant_id)
            )
        ).all()
    )

    rows: list[MerchantRow] = []
    for merchant in merchants:
        rows.append(
            MerchantRow(
                id=merchant.id,
                telegram_id=merchant.telegram_id,
                title=merchant.title,
                status=merchant.status,
                plan=getattr(merchant.plan, "value", str(merchant.plan)),
                created_at=merchant.created_at,
                wallets=wallets.get(merchant.id, 0),
                invoices=invoices.get(merchant.id, 0),
                paid=paid.get(merchant.id, 0),
                balance_minor=await balance_minor(session, merchant.id),
            )
        )
    return rows


async def balance_minor(session: AsyncSession, merchant_id: int) -> int:
    """Предоплаченный баланс мерчанта.

    Логика живёт в биллинге: там же, где начисления и списания. Две
    реализации одного денежного запроса рано или поздно разошлись бы,
    и панель показывала бы не тот баланс, по которому списывают.
    """
    from invora.services.billing import balance_minor as _balance

    return await _balance(session, merchant_id)


async def merchant_card(session: AsyncSession, merchant_id: int) -> MerchantCard | None:
    merchant = await session.get(Merchant, merchant_id)
    if merchant is None:
        return None
    wallets = list(
        (
            await session.execute(
                select(Wallet).where(Wallet.merchant_id == merchant_id).order_by(Wallet.id)
            )
        ).scalars()
    )
    invoices_total = (
        await session.scalar(
            select(_count(Invoice.id)).where(Invoice.merchant_id == merchant_id)
        )
        or 0
    )
    invoices_paid = (
        await session.scalar(
            select(_count(Invoice.id)).where(
                Invoice.merchant_id == merchant_id, Invoice.status == InvoiceStatus.PAID
            )
        )
        or 0
    )
    wallet_ids = [wallet.id for wallet in wallets]
    unmatched_open = 0
    if wallet_ids:
        unmatched_open = (
            await session.scalar(
                select(_count(UnmatchedTransfer.id)).where(
                    UnmatchedTransfer.wallet_id.in_(wallet_ids),
                    UnmatchedTransfer.resolved_invoice_id.is_(None),
                )
            )
            or 0
        )
    ledger = list(
        (
            await session.execute(
                select(LedgerEntry)
                .where(LedgerEntry.merchant_id == merchant_id)
                .order_by(LedgerEntry.created_at.desc(), LedgerEntry.id.desc())
                .limit(5)
            )
        ).scalars()
    )
    actions = list(
        (
            await session.execute(
                select(AuditLog)
                .where(AuditLog.merchant_id == merchant_id)
                .order_by(AuditLog.created_at.desc(), AuditLog.id.desc())
                .limit(5)
            )
        ).scalars()
    )
    return MerchantCard(
        merchant=merchant,
        wallets=wallets,
        invoices_total=invoices_total,
        invoices_paid=invoices_paid,
        unmatched_open=unmatched_open,
        balance_minor=await balance_minor(session, merchant_id),
        ledger=ledger,
        last_actions=actions,
    )


async def pending_count(session: AsyncSession) -> int:
    """Сколько заявок ждёт решения.

    Отдельным запросом, а не полем сводки: счётчик нужен подписи кнопки,
    и сводка не обязана пересчитываться целиком ради одной цифры.
    """
    return (
        await session.scalar(
            select(_count(Merchant.id)).where(Merchant.status == MerchantStatus.PENDING)
        )
        or 0
    )


async def pending_page(
    session: AsyncSession, *, page: int = 0, per_page: int = PENDING_PER_PAGE
) -> tuple[list[PendingRow], int]:
    """Страница заявок на модерацию.

    СТАРЫЕ СВЕРХУ, в отличие от списка мерчантов. Разница осознанная: в списке
    мерчантов интересно, кто пришёл последним, а здесь сверху должен быть тот,
    кто ждёт дольше всех — он сидит без доступа дольше всех, и именно его
    заявка уже неприлично старая.
    """
    total = await pending_count(session)
    rows = (
        await session.execute(
            select(Merchant)
            .where(Merchant.status == MerchantStatus.PENDING)
            .order_by(Merchant.created_at, Merchant.id)
            .offset(max(0, page) * per_page)
            .limit(per_page)
        )
    ).scalars()
    return [
        PendingRow(
            id=merchant.id,
            telegram_id=merchant.telegram_id,
            title=merchant.title,
            created_at=merchant.created_at,
            what=merchant.application_what,
            link=merchant.application_link,
            flow=merchant.application_flow,
            submitted_at=merchant.application_at,
        )
        for merchant in rows
    ], total


@dataclass(frozen=True, slots=True)
class PendingDigest:
    """Что ждёт решения: заполненные заявки и просто начатые подключения."""

    submitted: int = 0
    started: int = 0
    oldest: datetime | None = None

    @property
    def total(self) -> int:
        return self.submitted + self.started


async def pending_digest(session: AsyncSession) -> PendingDigest:
    """Сводка очереди для напоминания владельцу.

    РАЗДЕЛЕНИЕ НЕ КОСМЕТИКА. «Заполнил заявку» — это решение, которое владелец
    может принять сейчас. «Открыл бота и ушёл» — человек, которому можно
    написать (кнопка «Написать мерчанту» в карточке) или которого пока рано
    проверять. Слить их в одно число значило бы каждый раз выяснять, что
    именно ждёт решения, — а напоминание существует ровно затем, чтобы
    этого не выяснять вручную.
    """
    rows = (
        await session.execute(
            select(Merchant.application_at, Merchant.created_at).where(
                Merchant.status == MerchantStatus.PENDING
            )
        )
    ).all()
    submitted = [
        application_at for application_at, _ in rows if application_at is not None
    ]
    moments = submitted or [created for _, created in rows if created is not None]
    return PendingDigest(
        submitted=len(submitted),
        started=len(rows) - len(submitted),
        oldest=min(moments) if moments else None,
    )


async def set_merchant_status(
    session: AsyncSession,
    merchant: Merchant,
    status: MerchantStatus,
    *,
    admin_id: int,
    reason: str = "",
) -> None:
    """Приостановить или возобновить мерчанта, записав это в журнал."""
    previous = merchant.status
    merchant.status = status
    # Причина отказа относится к ТЕКУЩЕМУ решению. Открыли доступ — значит,
    # прежний отказ больше ничего не объясняет, и оставлять его на карточке
    # значило бы показывать владельцу старую причину рядом с работающим
    # мерчантом. История остаётся в журнале действий.
    if status is MerchantStatus.ACTIVE:
        merchant.application_reject_reason = None
    entry = await record_action(
        session,
        admin_id=admin_id,
        action=f"merchant.{status.value}",
        target=f"merchant:{merchant.id}",
        details=reason or t("adm.audit.was", status=previous.value),
    )
    entry.merchant_id = merchant.id


async def reject_application(
    session: AsyncSession,
    merchant: Merchant,
    *,
    admin_id: int,
    reason: str,
) -> None:
    """Отклонить заявку: доступ не открыт, причина сохранена.

    СОСТОЯНИЕ `rejected`, а не `suspended`, и это не терминологическая
    придирка. Приостановленный не может ничего: его остановил владелец.
    Отклонённый может ИСПРАВИТЬ заявку и отправить её заново — на этом
    держится обещание, написанное в руководстве и на витрине. Слить два
    состояния в одно значило бы либо отнять у человека возможность
    исправиться, либо пустить на паузу того, кого остановили намеренно.
    """
    merchant.status = MerchantStatus.REJECTED
    # Длина ограничена там же, где вводится причина: она уходит и в журнал,
    # и в сообщение, а простыня на десять экранов не читается ни там, ни там.
    merchant.application_reject_reason = reason[:500]
    entry = await record_action(
        session,
        admin_id=admin_id,
        action="merchant.rejected",
        target=f"merchant:{merchant.id}",
        details=t("adm.audit.rejected", reason=merchant.application_reject_reason),
    )
    entry.merchant_id = merchant.id


async def credit_package(
    session: AsyncSession,
    merchant: Merchant,
    *,
    amount_minor: int,
    description: str,
    admin_id: int,
) -> LedgerEntry:
    """Начислить предоплаченный пакет вручную.

    Автоматическое зачисление появится позже, когда будет понятен спрос.
    До тех пор владелец сервиса видит платёж и начисляет пакет кнопкой —
    и это честнее, чем показывать кнопку, за которой ничего не стоит.
    """
    entry = LedgerEntry(
        merchant_id=merchant.id,
        kind=LedgerKind.TOPUP,
        amount_minor=amount_minor,
        currency=CURRENCY,
        decimals=DECIMALS,
        description=description,
    )
    session.add(entry)
    await session.flush()
    await record_action(
        session,
        admin_id=admin_id,
        action="merchant.credit",
        target=f"merchant:{merchant.id}",
        details=t("adm.audit.credited", amount=amount_minor, note=description),
    )
    return entry


async def chain_heads(settings) -> dict[str, int | None]:  # noqa: ANN001 — Settings
    """Вершина цепи по каждой включённой сети. Только по явному запросу.

    Запрос к сети — сетевая операция, и делать её при каждом открытии экрана
    нельзя: любопытство не повод дёргать четыре сети. Поэтому это кнопка.

    Ошибка одной сети не должна скрывать остальные: недоступный провайдер —
    ровно то, что нужно УВИДЕТЬ на этом экране, поэтому вместо исключения
    в результат попадает None, а причина уходит в лог.
    """
    from invora.workers.main import build_adapters

    result: dict[str, int | None] = {}
    try:
        adapters = build_adapters(settings)
    except Exception as exc:  # noqa: BLE001 — неверная конфигурация сети
        logger.error("адаптеры сетей не собрались: %s", exc)
        return result
    for adapter in adapters:
        try:
            result[adapter.network] = await adapter.latest_block()
        except Exception as exc:  # noqa: BLE001 — сеть недоступна, это и показываем
            logger.warning("вершина цепи %s не получена: %s", adapter.network, exc)
            result[adapter.network] = None
    return result


async def invoice_page(
    session: AsyncSession, *, page: int = 0, per_page: int = 8
) -> tuple[list[InvoiceRow], int]:
    """Последние инвойсы по всем мерчантам вместе с числом страниц.

    Показываются самые свежие: владельцу сервиса нужен текущий поток,
    а не архив. Для разбора конкретного случая есть поиск по номеру.
    """
    total = await session.scalar(select(_count(Invoice.id))) or 0
    rows = (
        await session.execute(
            select(Invoice, Merchant)
            .join(Merchant, Merchant.id == Invoice.merchant_id)
            .order_by(Invoice.created_at.desc(), Invoice.id.desc())
            .offset(max(0, page) * per_page)
            .limit(per_page)
        )
    ).all()
    return [
        InvoiceRow(
            id=invoice.id,
            public_id=invoice.public_id,
            merchant_id=invoice.merchant_id,
            merchant_title=merchant.title,
            merchant_telegram_id=merchant.telegram_id,
            network=invoice.network,
            asset=invoice.asset,
            decimals=invoice.decimals,
            amount_raw=invoice.amount_raw,
            received_raw=invoice.received_raw,
            status=getattr(invoice.status, "value", str(invoice.status)),
            created_at=invoice.created_at,
            paid_at=invoice.paid_at,
        )
        for invoice, merchant in rows
    ], total


async def find_invoice(session: AsyncSession, public_id: str) -> InvoiceRow | None:
    """Найти инвойс по номеру, у любого мерчанта.

    Ради этого экран и нужен: мерчант присылает номер из своего бота,
    и владелец сервиса должен увидеть, чей это инвойс и что с ним.
    """
    row = (
        await session.execute(
            select(Invoice, Merchant)
            .join(Merchant, Merchant.id == Invoice.merchant_id)
            .where(Invoice.public_id == public_id.strip())
        )
    ).first()
    if row is None:
        return None
    invoice, merchant = row
    return InvoiceRow(
        id=invoice.id,
        public_id=invoice.public_id,
        merchant_id=invoice.merchant_id,
        merchant_title=merchant.title,
        merchant_telegram_id=merchant.telegram_id,
        network=invoice.network,
        asset=invoice.asset,
        decimals=invoice.decimals,
        amount_raw=invoice.amount_raw,
        received_raw=invoice.received_raw,
        status=getattr(invoice.status, "value", str(invoice.status)),
        created_at=invoice.created_at,
        paid_at=invoice.paid_at,
    )


async def unmatched_page(
    session: AsyncSession, *, page: int = 0, per_page: int = 8
) -> tuple[list[UnmatchedRow], int]:
    """Несопоставленные переводы по всем мерчантам, с подсказкой плательщика.

    Свежие сверху: старые разбираются в первую очередь, но увидеть надо
    в первую очередь новые — по ним ещё можно успеть ответить клиенту.
    """
    base = select(UnmatchedTransfer).where(
        UnmatchedTransfer.resolved_invoice_id.is_(None)
    )
    total = await session.scalar(select(_count(UnmatchedTransfer.id)).where(
        UnmatchedTransfer.resolved_invoice_id.is_(None)
    )) or 0
    rows = (
        await session.execute(
            base.add_columns(Merchant, Wallet)
            .join(Wallet, Wallet.id == UnmatchedTransfer.wallet_id)
            .join(Merchant, Merchant.id == Wallet.merchant_id)
            .order_by(UnmatchedTransfer.created_at.desc(), UnmatchedTransfer.id.desc())
            .offset(max(0, page) * per_page)
            .limit(per_page)
        )
    ).all()
    return [
        UnmatchedRow(
            id=transfer.id,
            merchant_id=merchant.id,
            merchant_title=merchant.title,
            merchant_telegram_id=merchant.telegram_id,
            network=transfer.network,
            asset=wallet.asset,
            decimals=6,
            amount_raw=transfer.amount_raw,
            from_address=transfer.from_address,
            tx_hash=transfer.tx_hash,
            block_number=transfer.block_number,
            comment=transfer.comment,
            created_at=transfer.created_at,
        )
        for transfer, merchant, wallet in rows
    ], total


async def unmatched_row(session: AsyncSession, transfer_id: int) -> UnmatchedRow | None:
    """Одна строка списка несопоставленных по её номеру."""
    row = (
        await session.execute(
            select(UnmatchedTransfer, Merchant, Wallet)
            .join(Wallet, Wallet.id == UnmatchedTransfer.wallet_id)
            .join(Merchant, Merchant.id == Wallet.merchant_id)
            .where(UnmatchedTransfer.id == transfer_id)
        )
    ).first()
    if row is None:
        return None
    transfer, merchant, wallet = row
    return UnmatchedRow(
        id=transfer.id,
        merchant_id=merchant.id,
        merchant_title=merchant.title,
        merchant_telegram_id=merchant.telegram_id,
        network=transfer.network,
        asset=wallet.asset,
        decimals=6,
        amount_raw=transfer.amount_raw,
        from_address=transfer.from_address,
        tx_hash=transfer.tx_hash,
        block_number=transfer.block_number,
        comment=transfer.comment,
        created_at=transfer.created_at,
    )


async def bind_unmatched_as_admin(
    session: AsyncSession,
    *,
    unmatched_id: int,
    invoice_public_id: str,
    admin_id: int,
) -> tuple[UnmatchedTransfer, Invoice, str]:
    """Привязать несопоставленный перевод к инвойсу от имени владельца сервиса.

    Отличие от мерчантской версии одно, но важное: границы задаёт не «мой
    кошелёк», а сам перевод. Мерчант берётся из кошелька, и инвойс ищется
    у него же. Иначе владелец сервиса мог бы привязать платёж одного мерчанта
    к инвойсу другого — это была бы не помощь, а порча чужих данных.
    """
    transfer = await session.get(UnmatchedTransfer, unmatched_id)
    if transfer is None:
        raise AdminError(t("err.transfer.not_found"))
    if transfer.resolved_at is not None:
        raise AdminError(t("err.transfer.bound"))

    wallet = await session.get(Wallet, transfer.wallet_id)
    if wallet is None:
        raise AdminError(t("err.transfer.wallet_missing"))

    invoice = await session.scalar(
        select(Invoice).where(
            Invoice.public_id == invoice_public_id.strip(),
            Invoice.merchant_id == wallet.merchant_id,
        )
    )
    if invoice is None:
        raise AdminError(
                    t("err.invoice.not_found_for_merchant", number=invoice_public_id)
                )
    if invoice.network != transfer.network or invoice.contract != transfer.contract:
        raise AdminError(
                    t(
                        "err.transfer.network_mismatch",
                        transfer=transfer.network,
                        invoice=invoice.network,
                    )
                )

    try:
        kind = await bind_unmatched_transfer(
            session, wallet=wallet, unmatched=transfer, invoice=invoice
        )
    except ValueError as exc:
        raise AdminError(str(exc)) from exc

    await record_action(
        session,
        admin_id=admin_id,
        action="unmatched.bind",
        target=f"unmatched:{transfer.id}",
        details=t("adm.audit.bound", invoice=invoice.public_id, kind=kind),
    )
    logger.warning(
        "владелец %s привязал перевод %s к инвойсу %s",
        admin_id,
        transfer.id,
        invoice.public_id,
    )
    return transfer, invoice, kind


async def queue_state(session: AsyncSession, *, limit: int = 5) -> QueueState:
    """Состояние очереди вебхуков.

    Показываются не только счётчики, но и ПОСЛЕДНИЕ ОШИБКИ: «провалено 3»
    без причины не подсказывает, что делать, а текст ошибки подсказывает.
    """
    counts = dict(
        (
            await session.execute(
                select(WebhookDelivery.status, _count(WebhookDelivery.id)).group_by(
                    WebhookDelivery.status
                )
            )
        ).all()
    )
    failures = (
        await session.execute(
            select(WebhookDelivery, Merchant)
            .join(Merchant, Merchant.id == WebhookDelivery.merchant_id)
            .where(WebhookDelivery.status == DeliveryStatus.FAILED)
            .order_by(WebhookDelivery.created_at.desc(), WebhookDelivery.id.desc())
            .limit(limit)
        )
    ).all()
    oldest = await session.scalar(
        select(func.min(WebhookDelivery.next_attempt_at)).where(
            WebhookDelivery.status == DeliveryStatus.PENDING
        )
    )
    return QueueState(
        pending=counts.get(DeliveryStatus.PENDING, 0),
        delivered=counts.get(DeliveryStatus.DELIVERED, 0),
        failed=counts.get(DeliveryStatus.FAILED, 0),
        failed_recent=[
            FailedDelivery(
                id=delivery.id,
                merchant_id=merchant.id,
                merchant_title=merchant.title,
                event_type=delivery.event_type,
                attempt=delivery.attempt,
                status_code=delivery.status_code,
                error=delivery.error,
                url=delivery.url,
                next_attempt_at=delivery.next_attempt_at,
            )
            for delivery, merchant in failures
        ],
        oldest_pending_at=oldest,
    )


async def requeue_delivery_as_admin(
    session: AsyncSession, *, delivery_id: int, admin_id: int
) -> WebhookDelivery:
    """Поставить проваленную доставку в очередь заново от имени владельца.

    Мерчант определяется по самой доставке: повтор под чужого мерчанта
    был бы попыткой отправить событие не тому, кто его ждёт.
    """
    delivery = await session.get(WebhookDelivery, delivery_id)
    if delivery is None:
        raise AdminError(t("err.delivery.not_found"))
    merchant = await session.get(Merchant, delivery.merchant_id)
    if merchant is None:
        raise AdminError(t("err.delivery.merchant_missing"))
    try:
        result = await requeue_delivery(session, merchant, delivery_id)
    except Exception as exc:  # noqa: BLE001 — доменный отказ, показываем как есть
        raise AdminError(str(exc)) from exc
    await record_action(
        session,
        admin_id=admin_id,
        action="queue.requeue",
        target=f"delivery:{delivery_id}",
        details=t(
            "adm.audit.requeued", event=delivery.event_type, merchant=merchant.id
        ),
    )
    return result
