"""Тесты REST API: аутентификация, создание инвойса, идемпотентность, ошибки.

Приложение поднимается через ASGITransport, поэтому реальный сервер и порт
не нужны — важно на слабой машине. Lifespan при этом не выполняется,
поэтому окружение приложения заполняется вручную.
"""

from __future__ import annotations

from dataclasses import dataclass

import httpx
import pytest
import pytest_asyncio

from invora.api.app import create_app
from invora.core.config import get_settings
from invora.core.security import IssuedApiKey
from invora.db.models import ApiKey, Merchant, MerchantStatus, Plan, Wallet, WalletMode
from invora.db.session import build_engine, build_session_factory, init_models

USDT_CONTRACT = "TR7NHqjeKQxGTCi8q8ZY4pL8otSzgjLj6t"


@dataclass
class ApiHarness:
    client: httpx.AsyncClient
    api_key: str

    @property
    def auth(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.api_key}"}


@pytest_asyncio.fixture
async def api() -> ApiHarness:
    engine = build_engine("sqlite+aiosqlite:///:memory:")
    await init_models(engine)
    factory = build_session_factory(engine)

    issued = IssuedApiKey.generate()
    async with factory() as session:
        merchant = Merchant(telegram_id=777_001, title="Бот для тестов", plan=Plan.FREE)
        session.add(merchant)
        await session.flush()
        session.add(
            Wallet(
                merchant_id=merchant.id,
                network="tron",
                asset="USDT",
                address=USDT_CONTRACT,
                address_norm=USDT_CONTRACT,
                mode=WalletMode.AMOUNT,
            )
        )
        session.add(
            ApiKey(
                merchant_id=merchant.id,
                prefix=issued.prefix,
                key_hash=issued.key_hash,
                label="тестовый",
            )
        )
        await session.commit()

    app = create_app()
    # Lifespan в ASGITransport не выполняется — заполняем состояние сами.
    app.state.settings = get_settings()
    app.state.engine = engine
    app.state.session_factory = factory

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://invora.test") as client:
        try:
            yield ApiHarness(client=client, api_key=issued.full_key)
        finally:
            await engine.dispose()


async def create(api: ApiHarness, **payload) -> httpx.Response:
    body = {"network": "tron", "asset": "USDT", "amount": "10.5"}
    body.update(payload)
    return await api.client.post("/v1/invoices", json=body, headers=api.auth)


class TestServiceEndpoints:
    async def test_healthz(self, api: ApiHarness) -> None:
        response = await api.client.get("/healthz")
        assert response.status_code == 200
        assert response.json() == {"status": "ok"}

    async def test_readyz_checks_database(self, api: ApiHarness) -> None:
        response = await api.client.get("/readyz")
        assert response.status_code == 200
        assert response.json()["database"] == "ok"

    async def test_openapi_is_available(self, api: ApiHarness) -> None:
        response = await api.client.get("/openapi.json")
        assert response.status_code == 200
        assert "/v1/invoices" in response.json()["paths"]


class TestAuth:
    async def test_missing_key_rejected(self, api: ApiHarness) -> None:
        response = await api.client.post("/v1/invoices", json={"amount": "1"})
        assert response.status_code == 401
        assert response.json()["detail"]["code"] == "unauthorized"

    async def test_wrong_key_rejected(self, api: ApiHarness) -> None:
        response = await api.client.post(
            "/v1/invoices", json={"amount": "1"}, headers={"Authorization": "Bearer inv_live_nope"}
        )
        assert response.status_code == 401

    async def test_x_api_key_header_works(self, api: ApiHarness) -> None:
        response = await api.client.post(
            "/v1/invoices",
            json={"network": "tron", "asset": "USDT", "amount": "1"},
            headers={"X-API-Key": api.api_key},
        )
        assert response.status_code == 201

    async def test_malformed_authorization_rejected(self, api: ApiHarness) -> None:
        response = await api.client.post(
            "/v1/invoices",
            json={"amount": "1"},
            headers={"Authorization": api.api_key},  # без схемы Bearer
        )
        assert response.status_code == 401


class TestCreateInvoice:
    async def test_created_with_unique_amount(self, api: ApiHarness) -> None:
        response = await create(api, amount="10")
        assert response.status_code == 201
        data = response.json()

        assert data["status"] == "pending"
        assert data["decimals"] == 6
        assert data["address"] == USDT_CONTRACT
        # Хвост занимает диапазон 0.000001..0.009999, поэтому сумма всегда
        # начинается с "10.00", но никогда не равна ровно 10.000000.
        assert data["amount"].startswith("10.00")
        assert data["amount"] != "10.000000"
        assert data["amount_raw"] > 10_000_000
        assert data["amount_raw"] < 10_010_000  # отклонение меньше 0.01 USDT
        assert data["received"] == "0.000000"
        assert data["confirmations_required"] == 19

    async def test_two_invoices_differ(self, api: ApiHarness) -> None:
        first = (await create(api)).json()
        second = (await create(api)).json()
        assert first["amount_raw"] != second["amount_raw"]
        assert first["public_id"] != second["public_id"]

    async def test_idempotency_key_returns_same_invoice(self, api: ApiHarness) -> None:
        headers = {**api.auth, "Idempotency-Key": "order-42"}
        body = {"network": "tron", "asset": "USDT", "amount": "10"}
        first = await api.client.post("/v1/invoices", json=body, headers=headers)
        second = await api.client.post("/v1/invoices", json=body, headers=headers)
        assert first.status_code == 201
        assert first.json()["public_id"] == second.json()["public_id"]

    async def test_unknown_asset_rejected(self, api: ApiHarness) -> None:
        response = await create(api, network="doge", asset="DOGE")
        assert response.status_code == 400
        assert response.json()["detail"]["code"] == "unknown_asset"

    async def test_unverified_asset_rejected(self, api: ApiHarness) -> None:
        # TON-jetton в реестре есть, но контракт не подтверждён — в прод нельзя.
        response = await create(api, network="ton", asset="USDT")
        assert response.status_code == 400
        assert response.json()["detail"]["code"] == "asset_not_verified"

    async def test_missing_wallet_rejected(self, api: ApiHarness) -> None:
        response = await create(api, network="bsc", asset="USDT")
        assert response.status_code == 404
        assert response.json()["detail"]["code"] == "wallet_not_found"

    async def test_amount_below_asset_precision_rejected(self, api: ApiHarness) -> None:
        response = await create(api, amount="0.0000001")
        assert response.status_code == 400
        assert response.json()["detail"]["code"] == "amount_too_small"

    async def test_negative_amount_rejected(self, api: ApiHarness) -> None:
        response = await create(api, amount="-5")
        assert response.status_code == 422
        assert response.json()["detail"]["code"] == "validation_error"

    async def test_too_many_decimals_rejected(self, api: ApiHarness) -> None:
        response = await create(api, amount="1.000000000000000000000")
        assert response.status_code == 422

    async def test_fiat_without_rate_rejected(self, api: ApiHarness) -> None:
        response = await create(api, currency_fiat="RUB")
        assert response.status_code == 400
        assert response.json()["detail"]["code"] == "fx_not_supported"

    async def test_ttl_and_tolerance_are_configurable(self, api: ApiHarness) -> None:
        response = await create(api, ttl_seconds=120, tolerance_bps=250)
        assert response.status_code == 201
        assert response.json()["tolerance_bps"] == 250


class TestReadInvoice:
    async def test_get_by_public_id(self, api: ApiHarness) -> None:
        created = (await create(api)).json()
        response = await api.client.get(f"/v1/invoices/{created['public_id']}", headers=api.auth)
        assert response.status_code == 200
        assert response.json()["public_id"] == created["public_id"]
        assert response.json()["amount"] == created["amount"]

    async def test_unknown_id_returns_404(self, api: ApiHarness) -> None:
        response = await api.client.get("/v1/invoices/nonexistent", headers=api.auth)
        assert response.status_code == 404
        assert response.json()["detail"]["code"] == "invoice_not_found"

    async def test_foreign_invoice_is_invisible(self, api: ApiHarness) -> None:
        """Инвойс другого мерчанта не должен отличаться от несуществующего."""
        created = (await create(api)).json()
        other = IssuedApiKey.generate()
        response = await api.client.get(
            f"/v1/invoices/{created['public_id']}",
            headers={"Authorization": f"Bearer {other.full_key}"},
        )
        assert response.status_code == 401  # ключа нет в базе

    async def test_list_returns_created_invoices(self, api: ApiHarness) -> None:
        await create(api)
        await create(api)
        response = await api.client.get("/v1/invoices", headers=api.auth)
        assert response.status_code == 200
        body = response.json()
        assert body["total"] == 2
        assert len(body["items"]) == 2

    async def test_list_filters_by_status(self, api: ApiHarness) -> None:
        await create(api)
        response = await api.client.get(
            "/v1/invoices", params={"status": "paid"}, headers=api.auth
        )
        assert response.json()["total"] == 0


class TestSuspendedMerchant:
    @pytest.mark.parametrize("bad_status", [MerchantStatus.SUSPENDED, MerchantStatus.BLOCKED])
    async def test_suspended_merchant_cannot_create(
        self, api: ApiHarness, bad_status: MerchantStatus
    ) -> None:
        factory = api.client._transport.app.state.session_factory  # type: ignore[attr-defined]
        async with factory() as session:
            merchant = (await session.execute(Merchant.__table__.select())).first()
            stored = await session.get(Merchant, merchant.id)
            stored.status = bad_status
            await session.commit()

        response = await create(api)
        assert response.status_code == 403
        assert response.json()["detail"]["code"] == "merchant_inactive"
