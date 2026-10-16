"""Воркер доставки вебхуков.

Очередь живёт в PostgreSQL, поэтому Redis в стеке не нужен. Строка очереди
берётся «в аренду»: перед отправкой `next_attempt_at` сдвигается вперёд, так
что второй воркер её не подхватит. Если процесс умрёт во время запроса,
аренда истечёт и доставка вернётся в работу — «ровно один раз» здесь
недостижим, и это осознанно: лучше повтор, чем потерянное уведомление
(получатель дедуплицирует по заголовку `X-Invora-Delivery`).

Повторы планирует этот воркер, а не диспетчер: спать внутри HTTP-вызова,
держа аренду, — плохая идея. Диспетчер создаётся с `max_attempts=1`.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from invora.core.security import SecretBox, SecurityError
from invora.db.models import DeliveryStatus, Merchant, WebhookDelivery, utcnow
from invora.i18n import language, recipient, t
from invora.services.notifications import notify_webhook_failed
from invora.webhooks.dispatcher import WebhookDispatcher

#: Язык ошибки, которая записывается в доставку и показывается потом.
#: У мерчанта язык берётся из его карточки, а при неизвестном — текущий
#: (у воркера это язык по умолчанию): запись без языка недопустима, иначе
#: она навсегда останется русской для англоязычного мерчанта.
def _stored(key: str, language_code: str | None, **values: object) -> str:
    with language(recipient(language_code)):
        return t(key, **values)

logger = logging.getLogger(__name__)


@dataclass
class DeliveryStats:
    claimed: int = 0
    delivered: int = 0
    retried: int = 0
    failed: int = 0


def dialect_name(session: AsyncSession) -> str:
    """Имя диалекта — от него зависит поддержка `SKIP LOCKED`."""
    try:
        return session.get_bind().dialect.name
    except Exception:  # noqa: BLE001 — при любой неясности считаем, что нет
        return ""


class WebhookDeliveryWorker:
    def __init__(
        self,
        *,
        session_factory: async_sessionmaker[AsyncSession],
        dispatcher: WebhookDispatcher,
        secret_box: SecretBox,
        max_attempts: int = 3,
        lease_seconds: int = 120,
        batch_size: int = 10,
    ) -> None:
        self._session_factory = session_factory
        self._dispatcher = dispatcher
        self._secret_box = secret_box
        self._max_attempts = max(1, max_attempts)
        self._lease_seconds = lease_seconds
        self._batch_size = batch_size

    async def claim(
        self, session: AsyncSession, now: datetime, limit: int
    ) -> list[WebhookDelivery]:
        statement = (
            select(WebhookDelivery)
            .where(
                WebhookDelivery.status == DeliveryStatus.PENDING,
                WebhookDelivery.next_attempt_at <= now,
            )
            .order_by(WebhookDelivery.next_attempt_at)
            .limit(limit)
        )
        # На PostgreSQL строки блокируются и пропускаются другими воркерами
        # (`SKIP LOCKED`). SQLite такого не умеет, но локально воркер один.
        if dialect_name(session) == "postgresql":
            statement = statement.with_for_update(skip_locked=True)

        deliveries = list((await session.execute(statement)).scalars().all())
        lease_until = now + timedelta(seconds=self._lease_seconds)
        for delivery in deliveries:
            delivery.next_attempt_at = lease_until
            delivery.attempt += 1
        await session.flush()
        return deliveries

    async def _target(
        self, session: AsyncSession, delivery: WebhookDelivery
    ) -> tuple[Merchant, str, str] | None:
        """Мерчант, текущие URL и секрет.

        URL берётся из карточки мерчанта, а не из снимка в доставке: если он
        исправил сломанный адрес, повторные попытки должны идти уже туда.
        """
        merchant = await session.get(Merchant, delivery.merchant_id)
        if merchant is None:
            delivery.error = _stored("hook.error.merchant_missing", None)
            return None
        if not merchant.webhook_url:
            delivery.error = _stored(
                "hook.error.no_url", merchant.language
            )
            return None
        if not merchant.webhook_secret_enc:
            delivery.error = _stored("hook.error.no_secret", merchant.language)
            return None
        try:
            secret = self._secret_box.decrypt(merchant.webhook_secret_enc)
        except SecurityError as exc:
            delivery.error = _stored(
                "hook.error.secret", merchant.language, reason=exc
            )
            return None
        return merchant, merchant.webhook_url, secret

    async def _deliver_one(self, session: AsyncSession, delivery: WebhookDelivery) -> str:
        """Обработать одну доставку. Возвращает delivered | retried | failed."""
        target = await self._target(session, delivery)
        if target is None:
            # Без URL или секрета повторять нечего — доставка безнадёжна.
            # Уведомлять мерчанта здесь не нужно: он сам не настроил приём.
            delivery.status = DeliveryStatus.FAILED
            logger.error("доставка %s провалена: %s", delivery.id, delivery.error)
            return "failed"

        merchant, url, secret = target
        # Ключ идемпотентности берётся из строки очереди, а не выдумывается
        # заново: все попытки одной доставки обязаны нести ОДИН ключ, иначе
        # получатель не отличит повтор от нового события. Номер строки для
        # этого и годится: доставка живёт ровно одну строку, и номер у неё
        # не меняется между попытками.
        delivery_key = f"dlv_{delivery.id}" if delivery.id is not None else None
        result = await self._dispatcher.deliver(
            url=url,
            secret=secret,
            event_type=delivery.event_type,
            data=delivery.payload,
            delivery_id=delivery_key,
            # Язык мерчанта: текст ошибки сохраняется в доставке и показывается
            # потом — в пульте и в уведомлении ему же.
            language_code=recipient(merchant.language),
        )
        delivery.url = url
        delivery.status_code = result.status_code
        delivery.response_snippet = result.response_snippet
        delivery.error = result.error
        delivery.signature = result.signature

        if result.ok:
            delivery.status = DeliveryStatus.DELIVERED
            delivery.delivered_at = utcnow()
            logger.info("доставка %s в %s успешна", delivery.id, url)
            return "delivered"

        if result.retryable and delivery.attempt < self._max_attempts:
            delay = self._dispatcher.backoff_delay(delivery.attempt)
            delivery.next_attempt_at = utcnow() + timedelta(seconds=delay)
            logger.warning(
                "доставка %s не удалась (%s), повтор через %.1f с",
                delivery.id,
                result.error,
                delay,
            )
            return "retried"

        delivery.status = DeliveryStatus.FAILED
        logger.error(
            "доставка %s окончательно провалена после %s попыток: %s",
            delivery.id,
            delivery.attempt,
            result.error,
        )
        # Молчание здесь означало бы, что мерчант перестал получать уведомления
        # о платежах и узнает об этом от клиента, не получившего доступ.
        await notify_webhook_failed(session, merchant=merchant, delivery=delivery)
        # И владельцу сервиса: продавец уведомление получит, а вот заметить
        # системную причину (недоступный адрес, сломанный приёмник, ошибка
        # в подписи) — работа владельца. Ключ описывает саму доставку, поэтому
        # повторные проходы цикла тревогу не повторяют.
        from invora.services.alerts import alert_owners_from_env

        await alert_owners_from_env(
            session,
            key="alert.owner.webhook_failed",
            values={
                "event": delivery.event_type,
                "merchant": merchant.title,
                "identifier": merchant.id,
                "attempts": delivery.attempt,
                "error": result.error,
            },
            dedup_key=f"delivery-failed:{delivery.id}",
        )
        return "failed"

    async def run_once(self) -> DeliveryStats:
        stats = DeliveryStats()
        async with self._session_factory() as session:
            deliveries = await self.claim(session, utcnow(), self._batch_size)
            stats.claimed = len(deliveries)
            for delivery in deliveries:
                outcome = await self._deliver_one(session, delivery)
                if outcome == "delivered":
                    stats.delivered += 1
                elif outcome == "retried":
                    stats.retried += 1
                else:
                    stats.failed += 1
            await session.commit()
        return stats
