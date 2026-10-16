"""Формирование и постановка в очередь вебхуков.

Вебхук — единственный способ, которым мерчант узнаёт о платеже, поэтому
событие обязано быть идемпотентным: повторный запуск конфirmer-а не должен
породить второе уведомление о том же платеже.

Все даты сериализуются в ISO-строки здесь, а не в JSON-колонке: SQLAlchemy
не умеет положить `datetime` в JSON, и падение случилось бы на первом платеже.
"""

from __future__ import annotations

import logging
from datetime import datetime

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from invora.i18n import t
from invora.core.money import format_raw
from invora.db.models import (
    DeliveryStatus,
    Invoice,
    Merchant,
    WebhookDelivery,
    utcnow,
)

logger = logging.getLogger(__name__)

EVENT_PAYMENT_CONFIRMED = "payment.confirmed"
EVENT_PAYMENT_REVERTED = "payment.reverted"
EVENT_INVOICE_EXPIRED = "invoice.expired"


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value is not None else None


def build_invoice_payload(
    invoice: Invoice,
    *,
    address: str,
    tx_hash: str | None = None,
    confirmations: int | None = None,
    reason: str | None = None,
) -> dict:
    """Тело вебхука. Суммы — строками: JSON-float в платежах недопустим."""
    decimals = invoice.decimals
    payload: dict = {
        "invoice_id": invoice.public_id,
        "status": invoice.status.value,
        "network": invoice.network,
        "asset": invoice.asset,
        "decimals": decimals,
        "address": address,
        "amount": format_raw(invoice.amount_raw, decimals),
        "amount_raw": invoice.amount_raw,
        "received": format_raw(invoice.received_raw, decimals),
        "received_raw": invoice.received_raw,
        "overpaid": format_raw(invoice.overpaid_raw, decimals),
        "confirmations_required": invoice.confirmations_required,
        "expires_at": _iso(invoice.expires_at),
        "paid_at": _iso(invoice.paid_at),
        "created_at": _iso(invoice.created_at),
    }
    if tx_hash is not None:
        payload["tx_hash"] = tx_hash
    if confirmations is not None:
        payload["confirmations"] = confirmations
    if reason is not None:
        payload["reason"] = reason
    return payload


def _invoice_dedup_key(invoice: Invoice, event_type: str) -> str:
    return f"invoice:{invoice.id}:{event_type}"


async def _dedup_taken(
    session: AsyncSession, merchant_id: int, dedup_key: str
) -> bool:
    result = await session.execute(
        select(WebhookDelivery.id).where(
            WebhookDelivery.merchant_id == merchant_id,
            WebhookDelivery.dedup_key == dedup_key,
        )
    )
    return result.first() is not None


async def enqueue(
    session: AsyncSession,
    *,
    merchant: Merchant,
    event_type: str,
    payload: dict,
    invoice: Invoice | None = None,
    dedup_key: str | None = None,
    now: datetime | None = None,
) -> WebhookDelivery | None:
    """Поставить событие в очередь доставки.

    Возвращает None, если доставлять некуда или событие уже поставлено.
    Отсутствие URL — не ошибка: инвойс всё равно закрыт, и статус виден в API.

    Идемпотентность держится на уникальном индексе `uq_webhook_dedup`, а не
    на проверке перед вставкой: при гонке двух проходов проверка не спасает,
    а мерчант получил бы два одинаковых уведомления о платеже.
    """
    if not merchant.webhook_url:
        logger.info(
            "мерчант %s без webhook_url: событие %s не доставляется",
            merchant.id,
            event_type,
        )
        return None

    key = dedup_key
    if key is None and invoice is not None:
        key = _invoice_dedup_key(invoice, event_type)

    if key is not None and await _dedup_taken(session, merchant.id, key):
        logger.debug("событие %s уже поставлено", key)
        return None

    delivery = WebhookDelivery(
        merchant_id=merchant.id,
        invoice_id=invoice.id if invoice is not None else None,
        event_type=event_type,
        url=merchant.webhook_url,
        payload=payload,
        status=DeliveryStatus.PENDING,
        attempt=0,
        next_attempt_at=now or utcnow(),
        dedup_key=key,
    )
    try:
        # SAVEPOINT: конфликт уникального индекса не должен убивать внешнюю
        # транзакцию и всю работу воркера.
        async with session.begin_nested():
            session.add(delivery)
            await session.flush()
    except IntegrityError:
        logger.debug("событие %s поставлено параллельным проходом", key)
        return None
    await session.flush()
    return delivery


async def notify_payment_confirmed(
    session: AsyncSession,
    *,
    merchant: Merchant,
    invoice: Invoice,
    address: str,
    tx_hash: str,
    confirmations: int,
) -> WebhookDelivery | None:
    return await enqueue(
        session,
        merchant=merchant,
        invoice=invoice,
        event_type=EVENT_PAYMENT_CONFIRMED,
        payload=build_invoice_payload(
            invoice, address=address, tx_hash=tx_hash, confirmations=confirmations
        ),
    )


async def notify_payment_reverted(
    session: AsyncSession,
    *,
    merchant: Merchant,
    invoice: Invoice,
    address: str,
    tx_hash: str,
    reason: str,
) -> WebhookDelivery | None:
    """Платёж откатился из-за реорга.

    Мерчант уже мог выдать товар по предыдущему уведомлению, поэтому молчать
    нельзя: это отдельное событие, а не «ничего не произошло».
    """
    return await enqueue(
        session,
        merchant=merchant,
        invoice=invoice,
        event_type=EVENT_PAYMENT_REVERTED,
        payload=build_invoice_payload(
            invoice, address=address, tx_hash=tx_hash, reason=reason
        ),
    )


async def notify_invoice_expired(
    session: AsyncSession, *, merchant: Merchant, invoice: Invoice, address: str
) -> WebhookDelivery | None:
    return await enqueue(
        session,
        merchant=merchant,
        invoice=invoice,
        event_type=EVENT_INVOICE_EXPIRED,
        payload=build_invoice_payload(invoice, address=address),
    )


# --- Разбор неудачных доставок ----------------------------------------------


class WebhookError(Exception):
    """Действие с доставкой невозможно. Причина понятна вызывающему."""


async def list_deliveries(
    session: AsyncSession,
    merchant: Merchant,
    *,
    limit: int = 20,
    status: DeliveryStatus | None = None,
) -> list[WebhookDelivery]:
    statement = (
        select(WebhookDelivery)
        .where(WebhookDelivery.merchant_id == merchant.id)
        .order_by(WebhookDelivery.id.desc())
        .limit(limit)
    )
    if status is not None:
        statement = statement.where(WebhookDelivery.status == status)
    return list((await session.execute(statement)).scalars().all())


async def count_deliveries(
    session: AsyncSession, merchant: Merchant, *, status: DeliveryStatus
) -> int:
    """Сколько доставок мерчанта в таком состоянии.

    Отдельный запрос на состояние, а не «общее число и вычитание»: состояний
    три, и вычитание рано или поздно посчитало бы одно из них дважды.
    """
    result = await session.execute(
        select(func.count(WebhookDelivery.id)).where(
            WebhookDelivery.merchant_id == merchant.id,
            WebhookDelivery.status == status,
        )
    )
    return int(result.scalar() or 0)


async def count_failed_deliveries(session: AsyncSession, merchant: Merchant) -> int:
    return await count_deliveries(session, merchant, status=DeliveryStatus.FAILED)


async def get_delivery(
    session: AsyncSession, merchant: Merchant, delivery_id: int
) -> WebhookDelivery:
    delivery = await session.get(WebhookDelivery, delivery_id)
    if delivery is None or delivery.merchant_id != merchant.id:
        raise WebhookError(t("err.delivery.not_found"))
    return delivery


async def requeue_delivery(
    session: AsyncSession,
    merchant: Merchant,
    delivery_id: int,
    *,
    now: datetime | None = None,
) -> WebhookDelivery:
    """Поставить проваленную доставку в очередь заново.

    Существующая строка переиспользуется, а не создаётся новая: уникальный
    индекс по `(merchant_id, dedup_key)` не дал бы вставить вторую, и событие
    потерялось бы навсегда. Именно поэтому строка при провале не удаляется.

    Повторять можно только проваленное: доставленное повторять нельзя
    (мерчант получил бы дубль), а находящееся в работе — незачем.
    """
    delivery = await get_delivery(session, merchant, delivery_id)
    if delivery.status is not DeliveryStatus.FAILED:
        raise WebhookError(
                    t("err.delivery.not_failed", status=delivery.status.value)
                )
    delivery.status = DeliveryStatus.PENDING
    delivery.attempt = 0
    delivery.next_attempt_at = now or utcnow()
    # Ошибка не стирается: она объясняет, почему доставка провалилась,
    # и будет перезаписана следующей попыткой.
    await session.flush()
    logger.info("доставка %s поставлена в очередь заново", delivery.id)
    return delivery
