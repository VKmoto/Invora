"""Схемы учёта платежей в Telegram Stars."""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, Field, field_validator

from invora.db.models import StarsPayment
from invora.services.stars import MAX_STARS_PER_PAYMENT, STARS_CURRENCY


class StarsPaymentRequest(BaseModel):
    """Событие `successful_payment` от бота мерчанта."""

    telegram_payment_charge_id: str = Field(min_length=1, max_length=255)
    amount: int = Field(gt=0, le=MAX_STARS_PER_PAYMENT, examples=[100])
    currency: str = Field(default=STARS_CURRENCY, max_length=8)
    provider_payment_charge_id: str | None = Field(default=None, max_length=255)
    #: То, что мерчант передал в `sendInvoice`. Если это public_id нашего
    #: инвойса, платёж будет связан с ним для отчётности.
    payload: str | None = Field(default=None, max_length=255)
    telegram_user_id: int | None = Field(default=None, ge=0)
    paid_at: datetime | None = None

    @field_validator("telegram_payment_charge_id")
    @classmethod
    def _not_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("идентификатор платежа не может быть пустым")
        return value.strip()


class StarsPaymentResponse(BaseModel):
    id: int
    telegram_payment_charge_id: str
    amount: int
    currency: str
    payload: str | None = None
    invoice_id: str | None = None
    telegram_user_id: int | None = None
    refunded: bool
    paid_at: datetime | None = None
    refunded_at: datetime | None = None
    created_at: datetime

    @classmethod
    def from_payment(cls, payment: StarsPayment) -> StarsPaymentResponse:
        return cls(
            id=payment.id,
            telegram_payment_charge_id=payment.telegram_payment_charge_id,
            amount=payment.amount,
            currency=payment.currency,
            payload=payment.payload,
            invoice_id=payment.invoice_public_id,
            telegram_user_id=payment.telegram_user_id,
            refunded=payment.refunded,
            paid_at=payment.paid_at,
            refunded_at=payment.refunded_at,
            created_at=payment.created_at,
        )


class StarsPaymentCreated(BaseModel):
    """Ответ на приём платежа.

    `created=false` означает, что платёж уже был учтён: бот мерчанта может
    повторять отправку, и это не ошибка.
    """

    created: bool
    payment: StarsPaymentResponse


class StarsPaymentList(BaseModel):
    items: list[StarsPaymentResponse]
    total: int
    net_stars: int
    gross_stars: int
    refunded_stars: int


class StarsRefundRequest(BaseModel):
    telegram_payment_charge_id: str = Field(min_length=1, max_length=255)
