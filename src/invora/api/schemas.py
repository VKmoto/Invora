"""Схемы запросов и ответов REST API."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal

from pydantic import BaseModel, Field, field_validator

from invora.core.money import format_raw
from invora.core.payment_links import invoice_links, links_as_dict
from invora.db.models import Invoice


def _go_links_for(*, base_url: str, secret: str, links: dict[str, str]) -> dict[str, str]:
    """https-ссылки нашего редиректа для схем из `links`.

    Считаются из уже готовых ссылок, а не из счёта заново: одна сборка ссылок
    на ответ, и `links_go` физически не может разойтись с `links`.
    Пустой адрес или локальный хост — пустой словарь (см. `core.go_links`).
    """
    from invora.core.go_links import encode_target, is_usable_base, go_url

    if not is_usable_base(base_url):
        return {}
    scheme_links = {
        key: url
        for key, url in links.items()
        if not url.lower().startswith(("http://", "https://"))
    }
    result: dict[str, str] = {}
    for key, url in scheme_links.items():
        try:
            result[key] = go_url(base_url, url, secret=secret)
        except Exception:  # noqa: BLE001 — схема вне белого списка: без ссылки
            continue
    return result


def _links_for(invoice: Invoice, address: str) -> dict[str, str]:
    """Ссылки на оплату для ответа API.

    Неизвестный актив или сеть — НЕ повод ронять ответ: счёт и его адрес
    важнее ссылок, и интеграция должна получить их даже тогда, когда ссылку
    построить не из чего. Поэтому здесь пустой словарь, а не исключение.
    """
    return links_as_dict(
        invoice_links(
            network=invoice.network,
            asset_symbol=invoice.asset,
            address=address,
            amount_raw=invoice.amount_raw,
            decimals=invoice.decimals,
        )
    )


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
    #: Ссылки на оплату «кошелёк → ссылка»: адрес и сумма уже подставлены,
    #: покупателю не нужно вводить их руками. Поле ДОБАВЛЕНО, а не изменено:
    #: существующие интеграции, которые его не читают, работают как раньше.
    #: Ключи — `metamask`, `eip681`, `trust`, `solana_pay`, `tonkeeper`, `ton`.
    #: Ссылки со схемой (`ethereum:`, `solana:`, `ton://`) годятся для QR
    #: и для текста сообщения; кнопкой в Telegram их поставить нельзя,
    #: для этого в наборе есть https-ссылки кошельков.
    links: dict[str, str] = {}
    #: Те же ссылки, но https-адресами НАШЕГО редиректа (`/go/<токен>`),
    #: которые уводят в кошелёк. Зачем: схему (`ethereum:`, `trust://`,
    #: `solana:`) бот мерчанта не может поставить кнопкой — Telegram её
    #: не принимает. Готовая https-ссылка ставится, а редирект открывает
    #: кошелёк. Ключи те же, что в `links`. Пустой словарь означает, что
    #: адрес сервиса неизвестен или локальный: собрать рабочую кнопку
    #: в этом случае нельзя, и честнее не отдавать ссылку вовсе.
    links_go: dict[str, str] = {}

    @classmethod
    def from_invoice(
        cls,
        invoice: Invoice,
        address: str,
        *,
        base_url: str = "",
        secret: str = "",
    ) -> InvoiceResponse:
        """Ответ по счёту. `base_url` — адрес, по которому вызвали сервис."""
        decimals = invoice.decimals
        links = _links_for(invoice, address)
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
            links=links,
            links_go=_go_links_for(base_url=base_url, secret=secret, links=links),
        )


class InvoiceListResponse(BaseModel):
    items: list[InvoiceResponse]
    total: int


class HealthResponse(BaseModel):
    status: str
    env: str
    version: str
