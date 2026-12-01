"""Воркер доставки сообщений мерчантам в Telegram.

Отправляет через Bot API напрямую по HTTP, а не через aiogram: воркер не должен
тянуть фреймворк бота, он шлёт один запрос. Токен тот же, что у `invora-bot`
(один бот не может иметь два токена).

Повторы — как у вебхуков: аренда строки, экспоненциальная задержка, отказ
при постоянных ошибках. Отдельный случай — 403: мерчант заблокировал бота,
и повторять бессмысленно.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime, timedelta

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from invora.db.models import (
    Merchant,
    MerchantNotification,
    NotificationStatus,
    utcnow,
)

logger = logging.getLogger(__name__)

DEFAULT_API_BASE = "https://api.telegram.org"
#: Мерчант заблокировал бота — повторять нечего.
PERMANENT_STATUSES = frozenset({400, 403})


@dataclass
class NotifyStats:
    claimed: int = 0
    sent: int = 0
    retried: int = 0
    failed: int = 0


@dataclass(frozen=True, slots=True)
class SendOutcome:
    ok: bool
    status_code: int | None = None
    error: str | None = None
    permanent: bool = False
    #: Telegram просит подождать столько секунд (поле `retry_after`).
    retry_after: float | None = None


def _dialect_name(session: AsyncSession) -> str:
    try:
        return session.get_bind().dialect.name
    except Exception:  # noqa: BLE001
        return ""


class TelegramNotifier:
    def __init__(
        self,
        *,
        session_factory: async_sessionmaker[AsyncSession],
        token: str,
        api_base: str = DEFAULT_API_BASE,
        timeout: float = 10.0,
        transport: httpx.AsyncBaseTransport | None = None,
        proxy: str | None = None,
        max_attempts: int = 3,
        lease_seconds: int = 120,
        batch_size: int = 20,
        backoff_base: float = 5.0,
    ) -> None:
        self._session_factory = session_factory
        self._token = token
        self._api_base = api_base.rstrip("/")
        self._timeout = timeout
        self._transport = transport
        # Прокси нужен там, где Bot API недоступен напрямую (см.
        # `Settings.telegram_proxy`). Транспорт и прокси одновременно не
        # задаются: транспорт подменяют в тестах, и прокси поверх него
        # отправил бы запросы мимо подделки.
        self._proxy = proxy if transport is None else None
        self._max_attempts = max(1, max_attempts)
        self._lease_seconds = lease_seconds
        self._batch_size = batch_size
        self._backoff_base = backoff_base

    def _url(self) -> str:
        return f"{self._api_base}/bot{self._token}/sendMessage"

    async def _send(self, chat_id: int, text: str) -> SendOutcome:
        payload = {
            "chat_id": chat_id,
            "text": text,
            "parse_mode": "HTML",
            "disable_web_page_preview": True,
        }
        try:
            async with httpx.AsyncClient(
                timeout=self._timeout, transport=self._transport, proxy=self._proxy
            ) as client:
                response = await client.post(self._url(), json=payload)
        except httpx.HTTPError as exc:
            return SendOutcome(ok=False, error=f"сеть: {type(exc).__name__}: {exc}")

        if response.status_code < 400:
            return SendOutcome(ok=True, status_code=response.status_code)

        retry_after: float | None = None
        description = response.text[:300]
        try:
            body = response.json()
            description = str(body.get("description") or description)
            parameters = body.get("parameters") or {}
            if parameters.get("retry_after") is not None:
                retry_after = float(parameters["retry_after"])
        except ValueError:
            pass

        return SendOutcome(
            ok=False,
            status_code=response.status_code,
            error=f"Telegram ответил {response.status_code}: {description}",
            permanent=response.status_code in PERMANENT_STATUSES,
            retry_after=retry_after,
        )

    async def claim(
        self, session: AsyncSession, now: datetime, limit: int
    ) -> list[MerchantNotification]:
        statement = (
            select(MerchantNotification)
            .where(
                MerchantNotification.status == NotificationStatus.PENDING,
                MerchantNotification.next_attempt_at <= now,
            )
            .order_by(MerchantNotification.next_attempt_at)
            .limit(limit)
        )
        if _dialect_name(session) == "postgresql":
            statement = statement.with_for_update(skip_locked=True)

        rows = list((await session.execute(statement)).scalars().all())
        lease_until = now + timedelta(seconds=self._lease_seconds)
        for row in rows:
            row.next_attempt_at = lease_until
            row.attempts += 1
        await session.flush()
        return rows

    def _delay(self, attempt: int, outcome: SendOutcome) -> float:
        if outcome.retry_after is not None:
            return max(1.0, outcome.retry_after)
        return self._backoff_base * (2 ** max(0, attempt - 1))

    async def _deliver(self, session: AsyncSession, row: MerchantNotification) -> str:
        merchant = await session.get(Merchant, row.merchant_id)
        if merchant is None:
            row.status = NotificationStatus.FAILED
            row.error = "мерчант не найден"
            return "failed"

        outcome = await self._send(merchant.telegram_id, row.text)
        row.error = outcome.error

        if outcome.ok:
            row.status = NotificationStatus.SENT
            row.sent_at = utcnow()
            logger.info("сообщение %s доставлено мерчанту %s", row.id, merchant.id)
            return "sent"

        if not outcome.permanent and row.attempts < self._max_attempts:
            delay = self._delay(row.attempts, outcome)
            row.next_attempt_at = utcnow() + timedelta(seconds=delay)
            logger.warning(
                "сообщение %s не доставлено (%s), повтор через %.0f с",
                row.id,
                outcome.error,
                delay,
            )
            return "retried"

        row.status = NotificationStatus.FAILED
        logger.error(
            "сообщение %s окончательно не доставлено после %s попыток: %s",
            row.id,
            row.attempts,
            outcome.error,
        )
        return "failed"

    async def run_once(self) -> NotifyStats:
        stats = NotifyStats()
        if not self._token:
            # Без токена отправлять нечем: молча выходим, а не крутим ошибки.
            return stats

        async with self._session_factory() as session:
            rows = await self.claim(session, utcnow(), self._batch_size)
            stats.claimed = len(rows)
            for row in rows:
                outcome = await self._deliver(session, row)
                if outcome == "sent":
                    stats.sent += 1
                elif outcome == "retried":
                    stats.retried += 1
                else:
                    stats.failed += 1
            await session.commit()
        return stats
