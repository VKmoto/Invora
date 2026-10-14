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
from datetime import datetime, timedelta, timezone

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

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

#: Сколько мерчантов на страницу списка. Восемь — это две колонки по четыре
#: кнопки: влезает на экран телефона, не превращаясь в список мелких кнопок.
MERCHANTS_PER_PAGE = 8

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
class MerchantCard:
    merchant: Merchant
    wallets: list[Wallet]
    invoices_total: int
    invoices_paid: int
    unmatched_open: int
    balance_minor: int
    ledger: list[LedgerEntry]
    last_actions: list[AuditLog]


def _count(column) -> object:  # noqa: ANN001 — внутренний помощник
    return func.count(column)


async def service_summary(session: AsyncSession) -> ServiceSummary:
    """Сводка по всему сервису. Один экран вместо походов по мерчантам."""
    since_24h = utcnow() - timedelta(hours=24)
    since_7d = utcnow() - timedelta(days=7)

    by_status = dict(
        (
            await session.execute(
                select(Merchant.status, _count(Merchant.id)).group_by(Merchant.status)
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
    return await session.scalar(select(_count(Merchant.id))) or 0


async def merchant_page(
    session: AsyncSession, *, page: int = 0, per_page: int = MERCHANTS_PER_PAGE
) -> list[MerchantRow]:
    """Страница списка мерчантов с их числами.

    Числа собираются отдельными запросами на страницу, а не по одному
    на мерчанта: иначе список из восьми строк сделал бы два десятка запросов,
    и на удалённой базе это заметно.
    """
    offset = max(0, page) * per_page
    merchants = list(
        (
            await session.execute(
                select(Merchant).order_by(Merchant.created_at.desc(), Merchant.id.desc())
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

    Считается по движениям, а не хранится отдельным полем: одно место правды
    надёжнее кэша, который может разойтись с журналом. На нынешних объёмах
    это дешёвая сумма по нескольким строкам.
    """
    total = await session.scalar(
        select(func.sum(LedgerEntry.amount_minor)).where(
            LedgerEntry.merchant_id == merchant_id
        )
    )
    return int(total or 0)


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
    entry = await record_action(
        session,
        admin_id=admin_id,
        action=f"merchant.{status.value}",
        target=f"merchant:{merchant.id}",
        details=reason or f"было: {previous.value}",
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
        currency="RUB",
        description=description,
    )
    session.add(entry)
    await session.flush()
    await record_action(
        session,
        admin_id=admin_id,
        action="merchant.credit",
        target=f"merchant:{merchant.id}",
        details=f"начислено {amount_minor}, {description}",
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


def format_moment(moment: datetime | None) -> str:
    """Момент времени в виде, пригодном для телефона.

    Время показывается в UTC с пометкой: владелец сервиса может быть в любом
    часовом поясе, и молча показывать «своё» время — верный способ запутаться
    при разборе инцидента.
    """
    if moment is None:
        return "—"
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(timezone.utc).strftime("%d.%m %H:%M UTC")
