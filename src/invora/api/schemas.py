"""Схемы запросов и ответов REST API."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal

from pydantic import BaseModel, Field, field_validator

from invora.core.money import format_raw
from invora.db.models import Invoice


class InvoiceCreateRequest(BaseModel):
    network: str = Field(default="tron", examples=["tron"])
    asset: str = Field(default="USDT", examples=["USDT"])
    #: Сумма в единицах актива, а не в младших разрядах. Передаётся строкой
    #: или числом, но внутри всегда Decimal — JSON-float здесь недопустим.
    amount: Decimal = Field(gt=0, examples=["10.50"])
    currency_fiat: str | None = Field(default=None, max_length=8, examples=["RUB"])
    amount_fiat: Decimal | None = Field(default=None, gt=0)
    ttl_seconds: int | None = Field(default=None, ge=60, le=86_400)
    tolerance_bps: int | None = Field(default=None, ge=0, le=1000)
    description: str | None = Field(default=None, max_length=255)

    @field_validator("network", "asset")
    @classmethod
    def _not_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("поле не может быть пустым")
        return value.strip()

    @field_validator("amount")
    @classmethod
    def _limit_precision(cls, value: Decimal) -> Decimal:
        # Больше 18 знаков не бывает ни в одном поддерживаемом активе;
        # всё, что дальше, — почти всегда ошибка вызывающего кода.
        exponent = -value.as_tuple().exponent
        if exponent > 18:
            raise ValueError("слишком много знаков после запятой (максимум 18)")
        return value


class InvoiceResponse(BaseModel):
    """Ответ по инвойсу. Все суммы — строки, чтобы не терять точность в JSON."""

    public_id: str
    status: str
    network: str
    asset: str
    address: str
    amount: str
    amount_raw: int
    decimals: int
    amount_base: str
    received: str
    overpaid: str
    confirmations_required: int
    tolerance_bps: int
    currency_fiat: str | None = None
    amount_fiat: str | None = None
    expires_at: datetime
    paid_at: datetime | None = None
    created_at: datetime

    @classmethod
    def from_invoice(cls, invoice: Invoice, address: str) -> InvoiceResponse:
        decimals = invoice.decimals
        return cls(
            public_id=invoice.public_id,
            status=invoice.status.value,
            network=invoice.network,
            asset=invoice.asset,
            address=address,
            amount=format_raw(invoice.amount_raw, decimals),
            amount_raw=invoice.amount_raw,
            decimals=decimals,
            amount_base=format_raw(invoice.amount_base_raw, decimals),
            received=format_raw(invoice.received_raw, decimals),
            overpaid=format_raw(invoice.overpaid_raw, decimals),
            confirmations_required=invoice.confirmations_required,
            tolerance_bps=invoice.tolerance_bps,
            currency_fiat=invoice.currency_fiat,
            amount_fiat=(
                format_raw(invoice.amount_fiat, 2) if invoice.amount_fiat is not None else None
            ),
            expires_at=invoice.expires_at,
            paid_at=invoice.paid_at,
            created_at=invoice.created_at,
        )


class InvoiceListResponse(BaseModel):
    items: list[InvoiceResponse]
    total: int


class HealthResponse(BaseModel):
    status: str
    env: str
    version: str
