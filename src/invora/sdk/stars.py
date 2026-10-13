"""Форвард платежей в звёздах из бота мерчанта в Invora.

Подключение в боте мерчанта (aiogram 3):

    from invora.sdk import StarsReporter
    from aiogram.types import Message, SuccessfulPayment

    reporter = StarsReporter(
        api_base_url="https://api.invora.example",
        api_key="inv_live_...",
    )

    @router.message(F.successful_payment)
    async def on_paid(message: Message, payment: SuccessfulPayment) -> None:
        await reporter.report(payment, telegram_user_id=message.from_user.id)
        await message.answer("Спасибо! Доступ открыт.")

Ошибка отправки в Invora **не** должна ломать бота мерчанта: пользователь уже
заплатил, и падать в его глазах нельзя. Поэтому по умолчанию сбой логируется,
а не поднимается исключением — `strict=True` нужен лишь там, где вызывающий
готов обработать отказ.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any, Protocol

import httpx

logger = logging.getLogger(__name__)


class SuccessfulPaymentLike(Protocol):
    """Минимум, который SDK берёт из `aiogram.types.SuccessfulPayment`.

    Протокол, а не импорт aiogram: SDK не должен тянуть в бота мерчанта
    зависимость и версию фреймворка.
    """

    telegram_payment_charge_id: str
    provider_payment_charge_id: str | None
    total_amount: int
    currency: str
    invoice_payload: str | None


def _extract(payment: SuccessfulPaymentLike) -> dict[str, Any]:
    return {
        "telegram_payment_charge_id": payment.telegram_payment_charge_id,
        "provider_payment_charge_id": payment.provider_payment_charge_id,
        "amount": payment.total_amount,
        "currency": payment.currency,
        "payload": payment.invoice_payload or None,
    }


@dataclass
class StarsReporter:
    """Отправка событий о звёздах в Invora."""

    api_base_url: str
    api_key: str
    timeout: float = 10.0
    strict: bool = False
    client: httpx.AsyncClient | None = field(default=None, repr=False)

    def _headers(self) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }

    async def _post(self, path: str, body: dict) -> dict | None:
        url = self.api_base_url.rstrip("/") + path
        try:
            if self.client is not None:
                response = await self.client.post(
                    url, json=body, headers=self._headers(), timeout=self.timeout
                )
            else:
                async with httpx.AsyncClient(timeout=self.timeout) as client:
                    response = await client.post(url, json=body, headers=self._headers())
        except httpx.HTTPError as exc:
            return self._fail(f"Invora недоступна: {type(exc).__name__}: {exc}")

        if response.status_code >= 400:
            return self._fail(
                f"Invora ответила {response.status_code}: {response.text[:300]}"
            )

        try:
            return response.json()
        except ValueError as exc:
            return self._fail(f"ответ Invora не разобран: {exc}")

    def _fail(self, message: str) -> dict | None:
        if self.strict:
            raise RuntimeError(message)
        # Платёж у пользователя уже прошёл: ломать бота мерчанта нельзя.
        logger.error("%s", message)
        return None

    async def report(
        self,
        payment: SuccessfulPaymentLike,
        *,
        telegram_user_id: int | None = None,
        paid_at: str | None = None,
    ) -> dict | None:
        """Передать платёж в Invora. Повторная отправка безопасна."""
        body = _extract(payment)
        if telegram_user_id is not None:
            body["telegram_user_id"] = telegram_user_id
        if paid_at is not None:
            body["paid_at"] = paid_at
        return await self._post("/v1/stars/payments", body)

    async def report_refund(self, telegram_payment_charge_id: str) -> dict | None:
        """Сообщить о возврате звёзд, иначе выручка в статистике останется завышенной."""
        return await self._post(
            "/v1/stars/refunds",
            {"telegram_payment_charge_id": telegram_payment_charge_id},
        )


async def report_stars_payment(
    payment: SuccessfulPaymentLike,
    *,
    api_base_url: str,
    api_key: str,
    telegram_user_id: int | None = None,
    strict: bool = False,
) -> dict | None:
    """Разовая отправка без создания объекта репортера."""
    reporter = StarsReporter(
        api_base_url=api_base_url, api_key=api_key, strict=strict
    )
    return await reporter.report(payment, telegram_user_id=telegram_user_id)


async def report_stars_refund(
    telegram_payment_charge_id: str,
    *,
    api_base_url: str,
    api_key: str,
    strict: bool = False,
) -> dict | None:
    reporter = StarsReporter(
        api_base_url=api_base_url, api_key=api_key, strict=strict
    )
    return await reporter.report_refund(telegram_payment_charge_id)
