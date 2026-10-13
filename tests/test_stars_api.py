"""Тесты REST API учёта звёзд."""

from __future__ import annotations

import httpx

from tests.conftest import ApiHarness


async def record(api: ApiHarness, **payload) -> httpx.Response:
    body = {"telegram_payment_charge_id": "charge-1", "amount": 100}
    body.update(payload)
    return await api.client.post("/v1/stars/payments", json=body, headers=api.auth)


class TestAuth:
    async def test_missing_key_rejected(self, api: ApiHarness) -> None:
        response = await api.client.post(
            "/v1/stars/payments",
            json={"telegram_payment_charge_id": "c", "amount": 1},
        )
        assert response.status_code == 401

    async def test_list_requires_key(self, api: ApiHarness) -> None:
        assert (await api.client.get("/v1/stars/payments")).status_code == 401


class TestRecordEndpoint:
    async def test_creates_payment(self, api: ApiHarness) -> None:
        response = await record(api, amount=250)

        assert response.status_code == 200
        body = response.json()
        assert body["created"] is True
        assert body["payment"]["amount"] == 250
        assert body["payment"]["currency"] == "XTR"
        assert body["payment"]["refunded"] is False

    async def test_repeat_returns_same_payment(self, api: ApiHarness) -> None:
        first = await record(api)
        second = await record(api)

        assert first.json()["payment"]["id"] == second.json()["payment"]["id"]
        assert first.json()["created"] is True
        # Повтор не ошибка: статус намеренно 200, признак — в поле created.
        assert second.status_code == 200
        assert second.json()["created"] is False

    async def test_payload_links_our_invoice(self, api: ApiHarness) -> None:
        created = await api.client.post(
            "/v1/invoices",
            json={"network": "tron", "asset": "USDT", "amount": "10"},
            headers=api.auth,
        )
        public_id = created.json()["public_id"]

        response = await record(api, payload=public_id)

        assert response.json()["payment"]["invoice_id"] == public_id
        assert response.json()["payment"]["payload"] == public_id

    async def test_unknown_payload_leaves_reference_empty(self, api: ApiHarness) -> None:
        response = await record(api, payload="order-42")
        assert response.json()["payment"]["invoice_id"] is None

    async def test_wrong_currency_rejected(self, api: ApiHarness) -> None:
        response = await record(api, currency="USD")
        assert response.status_code == 400
        assert response.json()["detail"]["code"] == "stars_rejected"

    async def test_zero_amount_rejected_by_validation(self, api: ApiHarness) -> None:
        response = await record(api, amount=0)
        assert response.status_code == 422
        assert response.json()["detail"]["code"] == "validation_error"

    async def test_blank_charge_id_rejected(self, api: ApiHarness) -> None:
        response = await record(api, telegram_payment_charge_id="   ")
        assert response.status_code == 422

    async def test_absurd_amount_rejected(self, api: ApiHarness) -> None:
        response = await record(api, amount=10_000_000)
        assert response.status_code == 422

    async def test_telegram_user_id_is_stored(self, api: ApiHarness) -> None:
        response = await record(api, telegram_user_id=555)
        assert response.json()["payment"]["telegram_user_id"] == 555


class TestRefundEndpoint:
    async def test_marks_refunded(self, api: ApiHarness) -> None:
        await record(api)

        response = await api.client.post(
            "/v1/stars/refunds",
            json={"telegram_payment_charge_id": "charge-1"},
            headers=api.auth,
        )

        assert response.status_code == 200
        assert response.json()["refunded"] is True
        assert response.json()["refunded_at"] is not None

    async def test_unknown_payment_returns_404(self, api: ApiHarness) -> None:
        response = await api.client.post(
            "/v1/stars/refunds",
            json={"telegram_payment_charge_id": "нет-такого"},
            headers=api.auth,
        )
        assert response.status_code == 404
        assert response.json()["detail"]["code"] == "stars_payment_not_found"

    async def test_repeat_refund_is_idempotent(self, api: ApiHarness) -> None:
        await record(api)
        first = await api.client.post(
            "/v1/stars/refunds",
            json={"telegram_payment_charge_id": "charge-1"},
            headers=api.auth,
        )
        second = await api.client.post(
            "/v1/stars/refunds",
            json={"telegram_payment_charge_id": "charge-1"},
            headers=api.auth,
        )
        assert first.status_code == 200
        assert second.status_code == 200
        assert second.json()["refunded"] is True


class TestListEndpoint:
    async def test_empty(self, api: ApiHarness) -> None:
        response = await api.client.get("/v1/stars/payments", headers=api.auth)

        assert response.status_code == 200
        body = response.json()
        assert body["items"] == []
        assert body["total"] == 0
        assert body["net_stars"] == 0

    async def test_totals_exclude_refunded_from_net(self, api: ApiHarness) -> None:
        await record(api, telegram_payment_charge_id="a", amount=100)
        await record(api, telegram_payment_charge_id="b", amount=50)
        await api.client.post(
            "/v1/stars/refunds",
            json={"telegram_payment_charge_id": "b"},
            headers=api.auth,
        )

        body = (await api.client.get("/v1/stars/payments", headers=api.auth)).json()

        assert body["total"] == 2
        assert body["net_stars"] == 100
        assert body["gross_stars"] == 150
        assert body["refunded_stars"] == 50

    async def test_limit_is_applied(self, api: ApiHarness) -> None:
        for index in range(5):
            await record(api, telegram_payment_charge_id=f"c{index}")
        body = (
            await api.client.get("/v1/stars/payments", params={"limit": 2}, headers=api.auth)
        ).json()
        assert len(body["items"]) == 2
        assert body["total"] == 5

    async def test_openapi_contains_stars_paths(self, api: ApiHarness) -> None:
        paths = (await api.client.get("/openapi.json")).json()["paths"]
        assert "/v1/stars/payments" in paths
        assert "/v1/stars/refunds" in paths
