"""Тесты разбора доставок вебхуков и повторной отправки.

Идемпотентность вебхуков держится на уникальном индексе, поэтому при провале
строка не удаляется, а переиспользуется. Без возможности повторить событие
мерчант, у которого час лежал вебхук, терял бы уведомления о платежах
навсегда.
"""

from __future__ import annotations

import secrets

import httpx
import pytest
from sqlalchemy import select

from invora.db.models import DeliveryStatus, WebhookDelivery, utcnow
from invora.services.webhooks import (
    WebhookError,
    count_failed_deliveries,
    get_delivery,
    list_deliveries,
    requeue_delivery,
)
from tests.conftest import ApiHarness

WEBHOOK_URL = "https://bot.example.com/invora/webhook"


async def seed_delivery(
    session,
    merchant,
    *,
    status: DeliveryStatus = DeliveryStatus.FAILED,
    dedup_key: str | None = None,
) -> WebhookDelivery:
    """Завести доставку.

    `dedup_key` по умолчанию уникален: уникальный индекс по
    `(merchant_id, dedup_key)` не даёт завести два одинаковых события — это
    и есть проверяемое свойство, поэтому тесты не должны его обходить.
    """
    delivery = WebhookDelivery(
        merchant_id=merchant.id,
        event_type="payment.confirmed",
        url=WEBHOOK_URL,
        payload={"invoice_id": "abc", "amount": "10.000000"},
        status=status,
        attempt=3,
        status_code=500,
        error="получатель ответил 500",
        next_attempt_at=utcnow(),
        dedup_key=dedup_key or f"invoice:{secrets.token_hex(8)}:payment.confirmed",
    )
    session.add(delivery)
    await session.flush()
    return delivery


class TestService:
    async def test_lists_newest_first(self, session, merchant) -> None:
        await seed_delivery(session, merchant)
        await seed_delivery(session, merchant, status=DeliveryStatus.DELIVERED)

        listed = await list_deliveries(session, merchant)

        assert len(listed) == 2
        assert listed[0].id > listed[1].id

    async def test_filters_by_status(self, session, merchant) -> None:
        await seed_delivery(session, merchant)
        await seed_delivery(session, merchant, status=DeliveryStatus.DELIVERED)

        failed = await list_deliveries(session, merchant, status=DeliveryStatus.FAILED)

        assert len(failed) == 1
        assert failed[0].status is DeliveryStatus.FAILED

    async def test_counts_only_own_failures(self, session, merchant) -> None:
        from invora.db.models import Merchant

        await seed_delivery(session, merchant)
        other = Merchant(telegram_id=888_001, title="Другой")
        session.add(other)
        await session.flush()
        await seed_delivery(session, other)

        assert await count_failed_deliveries(session, merchant) == 1

    async def test_requeue_resets_state(self, session, merchant) -> None:
        delivery = await seed_delivery(session, merchant)

        requeued = await requeue_delivery(session, merchant, delivery.id)

        assert requeued.status is DeliveryStatus.PENDING
        assert requeued.attempt == 0
        # Ошибка сохраняется: она объясняет причину, пока не перезаписана.
        assert requeued.error == "получатель ответил 500"

    async def test_requeue_reuses_the_same_row(self, session, merchant) -> None:
        """Новая строка нарушила бы уникальность dedup_key и потеряла событие."""
        delivery = await seed_delivery(session, merchant)
        await requeue_delivery(session, merchant, delivery.id)

        rows = (await session.execute(select(WebhookDelivery))).scalars().all()
        assert len(rows) == 1
        assert rows[0].id == delivery.id

    async def test_delivered_cannot_be_requeued(self, session, merchant) -> None:
        delivery = await seed_delivery(session, merchant, status=DeliveryStatus.DELIVERED)
        with pytest.raises(WebhookError, match="проваленную"):
            await requeue_delivery(session, merchant, delivery.id)

    async def test_pending_cannot_be_requeued(self, session, merchant) -> None:
        delivery = await seed_delivery(session, merchant, status=DeliveryStatus.PENDING)
        with pytest.raises(WebhookError, match="проваленную"):
            await requeue_delivery(session, merchant, delivery.id)

    async def test_unknown_delivery_rejected(self, session, merchant) -> None:
        with pytest.raises(WebhookError, match="не найдена"):
            await requeue_delivery(session, merchant, 999_999)

    async def test_other_merchant_delivery_is_invisible(self, session, merchant) -> None:
        from invora.db.models import Merchant

        other = Merchant(telegram_id=888_002, title="Другой")
        session.add(other)
        await session.flush()
        delivery = await seed_delivery(session, other)

        with pytest.raises(WebhookError, match="не найдена"):
            await get_delivery(session, merchant, delivery.id)
        with pytest.raises(WebhookError, match="не найдена"):
            await requeue_delivery(session, merchant, delivery.id)


class TestApi:
    async def _seed(self, api: ApiHarness, status: DeliveryStatus = DeliveryStatus.FAILED) -> int:
        async with api.session_factory() as session:
            from invora.db.models import Merchant

            merchant = await session.get(Merchant, api.merchant_id)
            delivery = await seed_delivery(session, merchant, status=status)
            await session.commit()
            return delivery.id

    async def test_requires_auth(self, api: ApiHarness) -> None:
        assert (await api.client.get("/v1/webhooks/deliveries")).status_code == 401

    async def test_lists_deliveries(self, api: ApiHarness) -> None:
        await self._seed(api)

        response = await api.client.get("/v1/webhooks/deliveries", headers=api.auth)

        assert response.status_code == 200
        body = response.json()
        assert body["total"] == 1
        assert body["failed"] == 1
        assert body["items"][0]["status"] == "failed"
        assert body["items"][0]["event_type"] == "payment.confirmed"
        assert body["items"][0]["payload"]["invoice_id"] == "abc"

    async def test_filters_by_status(self, api: ApiHarness) -> None:
        await self._seed(api, DeliveryStatus.DELIVERED)

        response = await api.client.get(
            "/v1/webhooks/deliveries",
            params={"status": "failed"},
            headers=api.auth,
        )

        assert response.json()["total"] == 0

    async def test_invalid_status_rejected(self, api: ApiHarness) -> None:
        response = await api.client.get(
            "/v1/webhooks/deliveries", params={"status": "не-статус"}, headers=api.auth
        )
        assert response.status_code == 400
        assert response.json()["detail"]["code"] == "invalid_status"

    async def test_resend_requeues(self, api: ApiHarness) -> None:
        delivery_id = await self._seed(api)

        response = await api.client.post(
            f"/v1/webhooks/deliveries/{delivery_id}/resend", headers=api.auth
        )

        assert response.status_code == 200
        assert response.json()["delivery"]["status"] == "pending"
        assert response.json()["delivery"]["attempt"] == 0

        listed = (
            await api.client.get("/v1/webhooks/deliveries", headers=api.auth)
        ).json()
        assert listed["failed"] == 0

    async def test_resend_delivered_returns_conflict(self, api: ApiHarness) -> None:
        delivery_id = await self._seed(api, DeliveryStatus.DELIVERED)

        response = await api.client.post(
            f"/v1/webhooks/deliveries/{delivery_id}/resend", headers=api.auth
        )

        assert response.status_code == 409
        assert response.json()["detail"]["code"] == "delivery_not_requeueable"

    async def test_resend_unknown_returns_conflict(self, api: ApiHarness) -> None:
        response = await api.client.post(
            "/v1/webhooks/deliveries/999999/resend", headers=api.auth
        )
        assert response.status_code == 409

    async def test_openapi_contains_paths(self, api: ApiHarness) -> None:
        paths = (await api.client.get("/openapi.json")).json()["paths"]
        assert "/v1/webhooks/deliveries" in paths
        assert "/v1/webhooks/deliveries/{delivery_id}/resend" in paths
