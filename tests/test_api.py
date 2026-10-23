"""Тесты REST API: аутентификация, создание инвойса, идемпотентность, ошибки.

Приложение поднимается через ASGITransport, поэтому реальный сервер и порт
не нужны — важно на слабой машине. Lifespan при этом не выполняется,
поэтому окружение приложения заполняется вручную.
"""

from __future__ import annotations

import httpx
import pytest
from sqlalchemy import select

from invora.core.security import IssuedApiKey
from invora.db.models import Invoice, InvoiceStatus, Merchant, MerchantStatus, Wallet, WalletMode
from tests.conftest import PAYER_ADDRESS, USDT_CONTRACT, ApiHarness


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

    async def test_readyz_explains_unavailable_database(
        self, api: ApiHarness, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """База не отвечает — в ответе ПРИЧИНА, а не пустая строка.

        23.10.2026 `/readyz` отдавал `"database": ""`: у сетевой ошибки пустой
        текст, и по ответу нельзя было понять, упала база или сломался запрос.
        """

        class BrokenFactory:
            def __call__(self):  # noqa: ANN204 — подменяет async_sessionmaker
                raise ConnectionResetError()

        monkeypatch.setattr(api.app.state, "session_factory", BrokenFactory())

        response = await api.client.get("/readyz")

        assert response.status_code == 503
        body = response.json()
        assert body["status"] == "degraded"
        assert "база недоступна" in body["database"]
        assert "ConnectionResetError" in body["database"]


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

    async def test_idempotent_repeat_keeps_the_invoice_address(
        self, api: ApiHarness
    ) -> None:
        """Повтор отдаёт адрес ИЗ СЧЁТА, а не из выбранного сейчас кошелька.

        За время между запросами кошелёк могли отключить и завести новый —
        тогда клиент получил бы адрес, которого в счёте нет, то есть заплатил
        бы «мимо» счёта. Случай не выдуманный: повтор как раз и происходит
        тогда, когда ответ не дошёл, а кошелёк в боте отключается одной кнопкой.
        """
        headers = {**api.auth, "Idempotency-Key": "order-77"}
        body = {"network": "tron", "asset": "USDT", "amount": "10"}
        first = await api.client.post("/v1/invoices", json=body, headers=headers)
        assert first.status_code == 201
        original_address = first.json()["address"]

        async with api.session_factory() as session:
            wallets = list((await session.execute(select(Wallet))).scalars().all())
            assert len(wallets) == 1
            wallets[0].is_active = False
            session.add(
                Wallet(
                    merchant_id=api.merchant_id,
                    network="tron",
                    asset="USDT",
                    address=PAYER_ADDRESS,
                    address_norm=PAYER_ADDRESS,
                    mode=WalletMode.AMOUNT,
                )
            )
            await session.commit()

        second = await api.client.post("/v1/invoices", json=body, headers=headers)

        assert second.status_code == 201
        assert second.json()["public_id"] == first.json()["public_id"]
        assert second.json()["address"] == original_address, (
            "повтор вернул адрес другого кошелька — платёж уйдёт мимо счёта"
        )

    async def test_unknown_asset_rejected(self, api: ApiHarness) -> None:
        response = await create(api, network="doge", asset="DOGE")
        assert response.status_code == 400
        assert response.json()["detail"]["code"] == "unknown_asset"

    async def test_unverified_asset_rejected(
        self, api: ApiHarness, unverified_asset
    ) -> None:
        # Актив есть в реестре, но контракт не подтверждён — в прод нельзя.
        response = await create(
            api, network=unverified_asset.network, asset=unverified_asset.symbol
        )
        assert response.status_code == 400
        assert response.json()["detail"]["code"] == "asset_not_verified"

    async def test_missing_wallet_rejected(self, api: ApiHarness) -> None:
        response = await create(api, network="bsc", asset="USDT")
        assert response.status_code == 404
        assert response.json()["detail"]["code"] == "wallet_not_found"

    async def test_bsc_invoice_uses_its_own_confirmations(self, api: ApiHarness) -> None:
        """Подтверждения для BSC берутся из своей настройки, а не из чужих.

        Раньше настройка `bsc_confirmations` не читалась вообще, и сеть молча
        получала значение Tron. Снаружи это не ошибка — счёт выставлялся, —
        но требование к глубине блока было чужим, а оно определяет, когда
        товар можно выдавать.
        """
        from invora.services.merchants import add_wallet

        async with api.session_factory() as session:
            merchant = await session.get(Merchant, api.merchant_id)
            await add_wallet(
                session,
                merchant,
                network="bsc",
                asset_symbol="USDT",
                address="0x" + "22" * 20,
            )
            await session.commit()

        expected = api.app.state.settings.bsc_confirmations
        response = await create(api, network="bsc", asset="USDT")

        assert response.status_code == 201
        assert response.json()["confirmations_required"] == expected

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


class TestCancelInvoice:
    """Отмена счёта через API: состояние становится `cancelled`, сумма свободна.

    Повторная отмена — 200, а не 409: клиент, у которого оборвалась связь
    на ответе, повторит запрос, и отказ за собственное же действие был бы
    странным ответом на корректный запрос.
    """

    async def test_cancel_marks_the_invoice(self, api: ApiHarness) -> None:
        created = (await create(api)).json()

        response = await api.client.post(
            f"/v1/invoices/{created['public_id']}/cancel", headers=api.auth
        )

        assert response.status_code == 200
        assert response.json()["status"] == "cancelled"
        # Повтор — то же состояние, а не ошибка.
        again = await api.client.post(
            f"/v1/invoices/{created['public_id']}/cancel", headers=api.auth
        )
        assert again.status_code == 200
        assert again.json()["status"] == "cancelled"

    async def test_unknown_invoice_is_404(self, api: ApiHarness) -> None:
        response = await api.client.post(
            "/v1/invoices/inv_нет_такого/cancel", headers=api.auth
        )
        assert response.status_code == 404
        assert response.json()["detail"]["code"] == "invoice_not_found"

    async def test_paid_invoice_is_refused(self, api: ApiHarness) -> None:
        """Отмена оплаченного счёта обесценила бы уже выданный товар."""
        created = (await create(api)).json()
        factory = api.client._transport.app.state.session_factory  # type: ignore[attr-defined]
        async with factory() as session:
            invoice = (
                await session.execute(
                    select(Invoice).where(Invoice.public_id == created["public_id"])
                )
            ).scalar_one()
            invoice.status = InvoiceStatus.PAID
            invoice.received_raw = invoice.amount_raw
            await session.commit()

        response = await api.client.post(
            f"/v1/invoices/{created['public_id']}/cancel", headers=api.auth
        )

        assert response.status_code == 409
        assert response.json()["detail"]["code"] == "invoice_not_cancellable"
