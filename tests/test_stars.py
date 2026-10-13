"""Тесты учёта платежей в Telegram Stars.

Ключевое свойство — идемпотентность: бот мерчанта может прислать одно и то же
событие повторно (сеть, рестарт), и второе зачисление было бы двойным учётом
выручки. Возврат тоже проверяется: без него статистика осталась бы завышенной.
"""

from __future__ import annotations

from datetime import datetime, timezone

import pytest
from sqlalchemy import select

from invora.db.models import Invoice, Merchant, StarsPayment, WebhookDelivery
from invora.services.stars import (
    EVENT_STARS_PAYMENT,
    EVENT_STARS_REFUNDED,
    MAX_STARS_PER_PAYMENT,
    StarsError,
    StarsPaymentInput,
    find_payment,
    list_payments,
    mark_refunded,
    record_payment,
    stars_totals,
)


def make_input(charge_id: str = "charge-1", amount: int = 100, **overrides) -> StarsPaymentInput:
    data = {
        "telegram_payment_charge_id": charge_id,
        "amount": amount,
    }
    data.update(overrides)
    return StarsPaymentInput(**data)


class TestValidation:
    @pytest.mark.parametrize(
        "overrides",
        [
            {"telegram_payment_charge_id": ""},
            {"telegram_payment_charge_id": "   "},
            {"currency": "USD"},
            {"amount": 0},
            {"amount": -5},
            {"amount": MAX_STARS_PER_PAYMENT + 1},
        ],
    )
    async def test_rejects_invalid_input(self, session, merchant, overrides) -> None:
        with pytest.raises(StarsError):
            await record_payment(session, merchant, make_input(**overrides))

    async def test_nothing_is_written_on_reject(self, session, merchant) -> None:
        with pytest.raises(StarsError):
            await record_payment(session, merchant, make_input(currency="EUR"))
        assert (await session.execute(select(StarsPayment))).scalars().all() == []


class TestRecordPayment:
    async def test_creates_payment(self, session, merchant) -> None:
        payment, created = await record_payment(session, merchant, make_input())

        assert created is True
        assert payment.amount == 100
        assert payment.currency == "XTR"
        assert payment.refunded is False
        assert payment.paid_at is not None

    async def test_repeat_is_idempotent(self, session, merchant) -> None:
        first, created_first = await record_payment(session, merchant, make_input())
        second, created_second = await record_payment(session, merchant, make_input())

        assert created_first is True
        assert created_second is False
        assert first.id == second.id
        stored = (await session.execute(select(StarsPayment))).scalars().all()
        assert len(stored) == 1

    async def test_charge_id_is_scoped_per_merchant(self, session, merchant) -> None:
        """Один идентификатор от Telegram не должен мешать другому мерчанту."""
        other = Merchant(telegram_id=777_999, title="Другой")
        session.add(other)
        await session.flush()

        first, created_first = await record_payment(session, merchant, make_input())
        second, created_second = await record_payment(session, other, make_input())

        assert created_first is True
        assert created_second is True
        assert first.id != second.id

    async def test_explicit_paid_at_is_preserved(self, session, merchant) -> None:
        moment = datetime(2026, 1, 15, 12, 0, tzinfo=timezone.utc)
        payment, _ = await record_payment(session, merchant, make_input(paid_at=moment))
        await session.refresh(payment)
        assert payment.paid_at == moment

    async def test_user_id_is_stored(self, session, merchant) -> None:
        payment, _ = await record_payment(
            session, merchant, make_input(telegram_user_id=123_456)
        )
        assert payment.telegram_user_id == 123_456

    async def test_raw_payload_is_stored(self, session, merchant) -> None:
        payment, _ = await record_payment(
            session, merchant, make_input(raw={"invoice_payload": "order-7"})
        )
        await session.refresh(payment)
        assert payment.raw == {"invoice_payload": "order-7"}


class TestInvoiceReference:
    async def test_links_invoice_by_payload(self, session, merchant) -> None:
        """Если мерчант передал public_id нашего инвойса, связь сохраняется."""
        from decimal import Decimal

        from invora.core.money import Asset, to_raw
        from invora.services.invoices import create_invoice
        from invora.services.merchants import add_wallet
        from tests.conftest import USDT_CONTRACT

        asset = Asset(network="tron", symbol="USDT", contract=USDT_CONTRACT, decimals=6)
        wallet = await add_wallet(
            session, merchant, network="tron", asset_symbol="USDT", address=USDT_CONTRACT
        )
        invoice, _, _ = await create_invoice(
            session,
            merchant=merchant,
            wallet=wallet,
            asset=asset,
            amount_base_raw=to_raw(Decimal("10"), 6),
            confirmations_required=19,
            ttl_seconds=1800,
            tolerance_bps=100,
        )

        payment, _ = await record_payment(
            session, merchant, make_input(payload=invoice.public_id)
        )

        assert payment.invoice_public_id == invoice.public_id
        # Сумма инвойса не меняется: звёзды и крипта — разные активы.
        await session.refresh(invoice)
        assert invoice.received_raw == 0

    async def test_unknown_payload_leaves_reference_empty(self, session, merchant) -> None:
        payment, _ = await record_payment(
            session, merchant, make_input(payload="не-наш-инвойс")
        )
        assert payment.invoice_public_id is None

    async def test_payload_is_kept_verbatim(self, session, merchant) -> None:
        """payload — идентификатор заказа мерчанта, его нельзя терять."""
        payment, _ = await record_payment(
            session, merchant, make_input(payload="order-42")
        )
        assert payment.payload == "order-42"


class TestWebhooks:
    async def test_payment_enqueues_event(
        self, session, merchant_with_webhook
    ) -> None:
        merchant, _secret = merchant_with_webhook
        payment, _ = await record_payment(session, merchant, make_input(amount=250))

        delivery = (await session.execute(select(WebhookDelivery))).scalars().one()
        assert delivery.event_type == EVENT_STARS_PAYMENT
        assert delivery.payload["amount"] == 250
        assert delivery.payload["currency"] == "XTR"
        assert delivery.payload["payment_id"] == payment.id
        assert delivery.dedup_key == f"stars:{payment.id}:{EVENT_STARS_PAYMENT}"
        # Даты в payload — строки, иначе JSON-колонка не примет значение.
        assert isinstance(delivery.payload["paid_at"], str)

    async def test_repeat_does_not_enqueue_twice(
        self, session, merchant_with_webhook
    ) -> None:
        merchant, _secret = merchant_with_webhook
        await record_payment(session, merchant, make_input())
        await record_payment(session, merchant, make_input())

        deliveries = (await session.execute(select(WebhookDelivery))).scalars().all()
        assert len(deliveries) == 1

    async def test_no_webhook_url_means_no_delivery(self, session, merchant) -> None:
        await record_payment(session, merchant, make_input())
        assert (await session.execute(select(WebhookDelivery))).scalars().all() == []


class TestRefund:
    async def test_marks_refunded_and_enqueues(self, session, merchant_with_webhook) -> None:
        merchant, _secret = merchant_with_webhook
        await record_payment(session, merchant, make_input())

        payment = await mark_refunded(session, merchant, "charge-1")

        assert payment.refunded is True
        assert payment.refunded_at is not None
        kinds = [
            item.event_type
            for item in (await session.execute(select(WebhookDelivery))).scalars()
        ]
        assert EVENT_STARS_PAYMENT in kinds
        assert EVENT_STARS_REFUNDED in kinds

    async def test_unknown_charge_raises(self, session, merchant) -> None:
        with pytest.raises(StarsError, match="не найден"):
            await mark_refunded(session, merchant, "нет-такого")

    async def test_double_refund_is_idempotent(self, session, merchant_with_webhook) -> None:
        merchant, _secret = merchant_with_webhook
        await record_payment(session, merchant, make_input())
        await mark_refunded(session, merchant, "charge-1")
        await mark_refunded(session, merchant, "charge-1")

        refunded_events = [
            item
            for item in (await session.execute(select(WebhookDelivery))).scalars()
            if item.event_type == EVENT_STARS_REFUNDED
        ]
        assert len(refunded_events) == 1

    async def test_refund_of_other_merchant_is_invisible(self, session, merchant) -> None:
        other = Merchant(telegram_id=777_998, title="Другой")
        session.add(other)
        await session.flush()
        await record_payment(session, other, make_input())

        with pytest.raises(StarsError, match="не найден"):
            await mark_refunded(session, merchant, "charge-1")


class TestTotals:
    async def test_empty(self, session, merchant) -> None:
        totals = await stars_totals(session, merchant)
        assert totals == {
            "payments": 0,
            "net_stars": 0,
            "gross_stars": 0,
            "refunded_count": 0,
            "refunded_stars": 0,
        }

    async def test_net_excludes_refunded(self, session, merchant) -> None:
        await record_payment(session, merchant, make_input("a", 100))
        await record_payment(session, merchant, make_input("b", 50))
        await mark_refunded(session, merchant, "b")

        totals = await stars_totals(session, merchant)

        assert totals["payments"] == 1
        assert totals["net_stars"] == 100
        assert totals["gross_stars"] == 150
        assert totals["refunded_count"] == 1
        assert totals["refunded_stars"] == 50

    async def test_list_is_newest_first(self, session, merchant) -> None:
        await record_payment(session, merchant, make_input("a", 10))
        await record_payment(session, merchant, make_input("b", 20))
        listed = await list_payments(session, merchant)
        assert [item.amount for item in listed] == [20, 10]

    async def test_find_payment(self, session, merchant) -> None:
        await record_payment(session, merchant, make_input("a"))
        assert await find_payment(session, merchant, "a") is not None
        assert await find_payment(session, merchant, "b") is None


class TestStatsIntegration:
    async def test_stars_appear_in_merchant_stats(self, session, merchant) -> None:
        from invora.services.merchants import merchant_stats

        await record_payment(session, merchant, make_input("a", 100))
        await record_payment(session, merchant, make_input("b", 50))
        await mark_refunded(session, merchant, "b")

        stats = await merchant_stats(session, merchant)

        assert stats.stars_payments == 1
        assert stats.stars_net == 100
        assert stats.stars_refunded == 50

    async def test_stars_do_not_leak_into_crypto_volumes(self, session, merchant) -> None:
        from decimal import Decimal

        from invora.core.money import Asset, to_raw
        from invora.db.models import InvoiceStatus
        from invora.services.invoices import create_invoice
        from invora.services.merchants import add_wallet, merchant_stats
        from tests.conftest import USDT_CONTRACT

        asset = Asset(network="tron", symbol="USDT", contract=USDT_CONTRACT, decimals=6)
        wallet = await add_wallet(
            session, merchant, network="tron", asset_symbol="USDT", address=USDT_CONTRACT
        )
        invoice, _, _ = await create_invoice(
            session,
            merchant=merchant,
            wallet=wallet,
            asset=asset,
            amount_base_raw=to_raw(Decimal("10"), 6),
            confirmations_required=19,
            ttl_seconds=1800,
            tolerance_bps=100,
        )
        invoice.status = InvoiceStatus.PAID
        invoice.received_raw = invoice.amount_raw
        await session.flush()

        await record_payment(session, merchant, make_input("a", 500))
        stats = await merchant_stats(session, merchant)

        assert len(stats.volumes) == 1
        assert stats.volumes[0].received_raw == invoice.amount_raw
        assert stats.stars_net == 500
