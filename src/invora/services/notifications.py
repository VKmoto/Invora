"""Очередь сообщений мерчанту в Telegram.

Зачем это нужно: если вебхук мерчанта сломан, он перестаёт узнавать
о платежах. Без уведомления он обнаружит проблему только по жалобе клиента,
который не получил доступ. Это потерянные деньги и репутация, а не косметика.

Сообщения идут через таблицу, а не отправляются напрямую из воркера доставки:
недоступность Telegram не должна приводить к потере уведомления.
"""

from __future__ import annotations

import html
import logging

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from invora.db.models import (
    Merchant,
    MerchantNotification,
    NotificationStatus,
    WebhookDelivery,
    utcnow,
)
from invora.i18n import language, t

logger = logging.getLogger(__name__)

KIND_WEBHOOK_FAILED = "webhook_failed"


def esc(value: object) -> str:
    return html.escape(str(value), quote=False)


async def notify(
    session: AsyncSession,
    *,
    merchant: Merchant,
    kind: str,
    text: str,
    dedup_key: str | None = None,
) -> MerchantNotification | None:
    """Поставить сообщение в очередь.

    Возвращает None, если такое сообщение уже стоит: идемпотентность держит
    уникальный индекс, а не проверка перед вставкой.
    """
    notification = MerchantNotification(
        merchant_id=merchant.id,
        kind=kind,
        text=text,
        status=NotificationStatus.PENDING,
        attempts=0,
        next_attempt_at=utcnow(),
        dedup_key=dedup_key,
    )
    try:
        async with session.begin_nested():
            session.add(notification)
            await session.flush()
    except IntegrityError:
        logger.debug("сообщение %s уже стоит в очереди", dedup_key)
        return None
    await session.flush()
    return notification


async def notify_webhook_failed(
    session: AsyncSession,
    *,
    merchant: Merchant,
    delivery: WebhookDelivery,
) -> MerchantNotification | None:
    """Сообщить, что уведомление о платеже не доставлено после всех попыток.

    Текст берётся из каталога языка МЕРЧАНТА, а не из языка апдейта: это
    сообщение отправляет воркер, у которого апдейта Telegram нет вовсе.
    Язык запомнен в `merchants.language` при обращении к боту; пустое значение
    означает «неизвестен», и тогда используется английский — показывать
    русский по догадке нельзя.
    """
    with language(merchant.language or "en"):
        text = t(
            "notify.webhook_failed",
            event=esc(delivery.event_type),
            url=esc(delivery.url),
            attempts=delivery.attempt,
            error=esc(delivery.error or t("notify.error_unknown")),
        )
    return await notify(
        session,
        merchant=merchant,
        kind=KIND_WEBHOOK_FAILED,
        text=text,
        dedup_key=f"webhook_failed:{delivery.id}",
    )


async def pending_notifications(
    session: AsyncSession, merchant: Merchant, *, limit: int = 20
) -> list[MerchantNotification]:
    result = await session.execute(
        select(MerchantNotification)
        .where(MerchantNotification.merchant_id == merchant.id)
        .order_by(MerchantNotification.id.desc())
        .limit(limit)
    )
    return list(result.scalars().all())
