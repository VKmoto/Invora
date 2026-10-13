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

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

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


async def _already_queued(
    session: AsyncSession, invoice_id: int, event_type: str
) -> bool:
    """Не ставить второе уведомление о том же событии по тому же инвойсу."""
    result = await session.execute(
        select(WebhookDelivery.id).where(
            WebhookDelivery.invoice_id == invoice_id,
            WebhookDelivery.event_type == event_type,
            WebhookDelivery.status.in_(
                (DeliveryStatus.PENDING.value, DeliveryStatus.DELIVERED.value)
            ),
        )
    )
    return result.first() is not None


async def enqueue(
    session: AsyncSession,
    *,
    merchant: Merchant,
    invoice: Invoice | None,
    event_type: str,
    payload: dict,
    now: datetime | None = None,
) -> WebhookDelivery | None:
    """Поставить событие в очередь доставки.

    Возвращает None, если доставлять некуда: у мерчанта не настроен URL.
    Это не ошибка — инвойс всё равно закрыт, и статус виден через API.
    """
    if not merchant.webhook_url:
        logger.info(
            "мерчант %s без webhook_url: событие %s не доставляется",
            merchant.id,
            event_type,
        )
        return None

    if invoice is not None and await _already_queued(session, invoice.id, event_type):
        logger.debug("событие %s по инвойсу %s уже в очереди", event_type, invoice.public_id)
        return None

    current = now or utcnow()
    delivery = WebhookDelivery(
        merchant_id=merchant.id,
        invoice_id=invoice.id if invoice is not None else None,
        event_type=event_type,
        url=merchant.webhook_url,
        payload=payload,
        status=DeliveryStatus.PENDING,
        attempt=0,
        next_attempt_at=current,
    )
    session.add(delivery)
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
