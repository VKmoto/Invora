"""Схемы разбора доставок вебхуков."""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel

from invora.db.models import WebhookDelivery


class DeliveryResponse(BaseModel):
    id: int
    event_type: str
    url: str
    status: str
    attempt: int
    status_code: int | None = None
    error: str | None = None
    next_attempt_at: datetime
    delivered_at: datetime | None = None
    created_at: datetime
    #: Тело события — чтобы мерчант мог разобрать проблему, не заглядывая в БД.
    payload: dict

    @classmethod
    def from_delivery(cls, delivery: WebhookDelivery) -> DeliveryResponse:
        return cls(
            id=delivery.id,
            event_type=delivery.event_type,
            url=delivery.url,
            status=delivery.status.value,
            attempt=delivery.attempt,
            status_code=delivery.status_code,
            error=delivery.error,
            next_attempt_at=delivery.next_attempt_at,
            delivered_at=delivery.delivered_at,
            created_at=delivery.created_at,
            payload=delivery.payload,
        )


class DeliveryList(BaseModel):
    items: list[DeliveryResponse]
    total: int
    #: Сколько доставок провалено окончательно — их имеет смысл повторять.
    failed: int


class DeliveryResendResponse(BaseModel):
    delivery: DeliveryResponse
    message: str
