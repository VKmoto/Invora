"""Тесты очереди: формирование вебхуков, воркер доставки, уборщик инвойсов."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import httpx
from sqlalchemy import select

from invora.core.money import Asset, to_raw
from invora.core.security import generate_webhook_secret, verify_webhook
from invora.db.models import (
    DeliveryStatus,
    Invoice,
    InvoiceStatus,
    Merchant,
    WebhookDelivery,
    utcnow,
)
from invora.services.invoices import create_invoice
from invora.services.webhooks import (
    EVENT_INVOICE_EXPIRED,
    EVENT_PAYMENT_CONFIRMED,
    build_invoice_payload,
    enqueue,
)
from invora.webhooks.dispatcher import WebhookDispatcher
from invora.workers.delivery import WebhookDeliveryWorker
from invora.workers.reaper import InvoiceReaper

USDT_CONTRACT = "TR7NHqjeKQxGTCi8q8ZY4pL8otSzgjLj6t"
PAYER = "TXFBqBbqJommqZf7BV8NNYzePh97UmJodJ"
WEBHOOK_URL = "https://bot.example.com/invora/webhook"
PUBLIC_IP = "93.184.216.34"
USDT = Asset(network="tron", symbol="USDT", contract=USDT_CONTRACT, decimals=6)
TEN_USDT = to_raw(Decimal("10"), 6)


def resolver_returning(*addresses: str):
    async def _resolve(_host: str) -> list[str]:
        return list(addresses)

    return _resolve


async def seed_merchant(
    factory,
    secret_box,
    *,
    webhook: bool = True,
    secret: str | None = None,
    language: str | None = None,
) -> int:
    async with factory() as session:
        merchant = Merchant(telegram_id=910_001, title="Бот", language=language)
        if webhook:
            merchant.webhook_url = WEBHOOK_URL
            if secret_box is not None:
                # Секрет задаётся снаружи, иначе тест не сможет проверить подпись.
                merchant.webhook_secret_enc = secret_box.encrypt(
                    secret or generate_webhook_secret()
                )
        session.add(merchant)
        await session.flush()
        from invora.db.models import Wallet, WalletMode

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
        await session.commit()
        return merchant.id


async def make_invoice(
    factory,
    *,
    ttl_seconds: int = 1800,
    now: datetime | None = None,
    confirmations_required: int = 19,
) -> int:
    async with factory() as session:
        merchant = (await session.execute(select(Merchant))).scalars().first()
        from invora.db.models import Wallet

        wallet = (await session.execute(select(Wallet))).scalars().first()
        invoice, _, _ = await create_invoice(
            session,
            merchant=merchant,
            wallet=wallet,
            asset=USDT,
            amount_base_raw=TEN_USDT,
            confirmations_required=confirmations_required,
            ttl_seconds=ttl_seconds,
            tolerance_bps=100,
            now=now,
        )
        await session.commit()
        return invoice.id


async def queue_event(factory, event_type: str = EVENT_PAYMENT_CONFIRMED) -> int | None:
    """Поставить событие в очередь. None означает, что оно уже стояло."""
    async with factory() as session:
        merchant = (await session.execute(select(Merchant))).scalars().first()
        invoice = (await session.execute(select(Invoice))).scalars().first()
        delivery = await enqueue(
            session,
            merchant=merchant,
            invoice=invoice,
            event_type=event_type,
            payload=build_invoice_payload(invoice, address=USDT_CONTRACT),
        )
        await session.commit()
        return delivery.id if delivery is not None else None


def make_worker(factory, secret_box, handler, *, max_attempts: int = 3, resolver=None):
    dispatcher = WebhookDispatcher(
        max_attempts=1,  # повторы планирует воркер, а не диспетчер
        transport=httpx.MockTransport(handler),
        resolver=resolver or resolver_returning(PUBLIC_IP),
    )
    return WebhookDeliveryWorker(
        session_factory=factory,
        dispatcher=dispatcher,
        secret_box=secret_box,
        max_attempts=max_attempts,
    )


class TestPayload:
    async def test_payload_is_json_serializable(self, session_factory) -> None:
        """datetime в JSON-колонку не влезет — падение случилось бы на первом платеже."""
        await seed_merchant(session_factory, None, webhook=False)
        await make_invoice(session_factory)
        async with session_factory() as session:
            invoice = (await session.execute(select(Invoice))).scalars().one()
            payload = build_invoice_payload(
                invoice, address=USDT_CONTRACT, tx_hash="ab" * 32, confirmations=19
            )
        encoded = json.dumps(payload)  # не должно бросить
        assert '"10.' in encoded

    async def test_amounts_are_strings_not_floats(self, session_factory) -> None:
        await seed_merchant(session_factory, None, webhook=False)
        await make_invoice(session_factory)
        async with session_factory() as session:
            invoice = (await session.execute(select(Invoice))).scalars().one()
            payload = build_invoice_payload(invoice, address=USDT_CONTRACT)
        assert isinstance(payload["amount"], str)
        assert isinstance(payload["amount_raw"], int)
        assert payload["amount_raw"] == invoice.amount_raw
        assert payload["decimals"] == 6
        # Даты — строки, а не объекты.
        assert isinstance(payload["expires_at"], str)

    async def test_skipped_without_webhook_url(self, session_factory, secret_box) -> None:
        await seed_merchant(session_factory, secret_box, webhook=False)
        await make_invoice(session_factory)
        async with session_factory() as session:
            merchant = (await session.execute(select(Merchant))).scalars().one()
            invoice = (await session.execute(select(Invoice))).scalars().one()
            result = await enqueue(
                session,
                merchant=merchant,
                invoice=invoice,
                event_type=EVENT_PAYMENT_CONFIRMED,
                payload={},
            )
            await session.commit()
        assert result is None
        async with session_factory() as session:
            assert (await session.execute(select(WebhookDelivery))).scalars().all() == []

    async def test_same_event_is_queued_once(self, session_factory, secret_box) -> None:
        """Повторный запуск конфирмера не должен слать второе уведомление."""
        await seed_merchant(session_factory, secret_box)
        await make_invoice(session_factory)
        first = await queue_event(session_factory)
        second = await queue_event(session_factory)  # второй раз то же событие
        assert first is not None
        assert second is None
        async with session_factory() as session:
            deliveries = (await session.execute(select(WebhookDelivery))).scalars().all()
        assert len(deliveries) == 1

    async def test_different_events_are_both_queued(self, session_factory, secret_box) -> None:
        await seed_merchant(session_factory, secret_box)
        await make_invoice(session_factory)
        await queue_event(session_factory, EVENT_PAYMENT_CONFIRMED)
        await queue_event(session_factory, EVENT_INVOICE_EXPIRED)
        async with session_factory() as session:
            deliveries = (await session.execute(select(WebhookDelivery))).scalars().all()
        assert len(deliveries) == 2


class TestDeliveryWorker:
    async def test_successful_delivery(self, session_factory, secret_box, webhook_secret) -> None:
        await seed_merchant(session_factory, secret_box, secret=webhook_secret)
        await make_invoice(session_factory)
        delivery_id = await queue_event(session_factory)
        captured: list[httpx.Request] = []

        def handler(request: httpx.Request) -> httpx.Response:
            captured.append(request)
            return httpx.Response(200, json={"ok": True})

        stats = await make_worker(session_factory, secret_box, handler).run_once()

        assert stats.claimed == 1
        assert stats.delivered == 1
        async with session_factory() as session:
            delivery = await session.get(WebhookDelivery, delivery_id)
            assert delivery.status is DeliveryStatus.DELIVERED
            assert delivery.delivered_at is not None
            assert delivery.attempt == 1
            assert delivery.status_code == 200
            assert delivery.signature is not None

        request = captured[0]
        # Подпись должна сходиться тем же секретом, что зашифрован у мерчанта.
        assert verify_webhook(
            webhook_secret, request.content, request.headers["X-Invora-Signature"]
        )

    async def test_server_error_schedules_retry(self, session_factory, secret_box) -> None:
        await seed_merchant(session_factory, secret_box)
        await make_invoice(session_factory)
        delivery_id = await queue_event(session_factory)

        def handler(_request: httpx.Request) -> httpx.Response:
            return httpx.Response(503)

        stats = await make_worker(session_factory, secret_box, handler).run_once()

        assert stats.retried == 1
        async with session_factory() as session:
            delivery = await session.get(WebhookDelivery, delivery_id)
            assert delivery.status is DeliveryStatus.PENDING
            assert delivery.attempt == 1
            assert delivery.next_attempt_at > utcnow()
            assert delivery.status_code == 503

    async def test_client_error_is_final(self, session_factory, secret_box) -> None:
        """4xx — осознанный ответ получателя, повторять нечего."""
        await seed_merchant(session_factory, secret_box)
        await make_invoice(session_factory)
        delivery_id = await queue_event(session_factory)
        calls: list[httpx.Request] = []

        def handler(request: httpx.Request) -> httpx.Response:
            calls.append(request)
            return httpx.Response(400, text="bad signature")

        stats = await make_worker(session_factory, secret_box, handler).run_once()

        assert stats.failed == 1
        assert len(calls) == 1
        async with session_factory() as session:
            delivery = await session.get(WebhookDelivery, delivery_id)
            assert delivery.status is DeliveryStatus.FAILED
            assert "400" in (delivery.error or "")

    async def test_error_is_stored_in_the_merchant_language(
        self, session_factory, secret_box
    ) -> None:
        """Текст ошибки доставки сохраняется на языке МЕРЧАНТА.

        Ошибка не отправляется сразу: она записывается в доставку и потом
        показывается — в пульте и в уведомлении мерчанту. Запиши мы её
        на языке запуска процесса, англоязычный мерчант читал бы русский
        текст, и исправить это было бы уже нельзя: строка сохранена.
        """
        await seed_merchant(session_factory, secret_box, language="en")
        await make_invoice(session_factory)
        await queue_event(session_factory)

        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(400, text="bad signature")

        await make_worker(session_factory, secret_box, handler).run_once()

        async with session_factory() as session:
            delivery = (
                await session.execute(select(WebhookDelivery))
            ).scalars().one()
            error = delivery.error or ""
            assert "the receiver answered 400" in error
            assert "получатель" not in error, "запись осталась русской"

    async def test_retry_carries_the_same_delivery_key(
        self, session_factory, secret_box
    ) -> None:
        """Повтор несёт ТОТ ЖЕ ключ доставки, а не новый.

        Получатель отсекает повторы по заголовку `X-Invora-Delivery`. Ключ,
        выдуманный заново на каждую попытку, делает это невозможным: три
        попытки одной доставки выглядят тремя новыми событиями. Проверка идёт
        через очередь, а не через диспетчер: именно воркер ходит в сеть
        по одной попытке за проход.
        """
        await seed_merchant(session_factory, secret_box)
        await make_invoice(session_factory)
        delivery_id = await queue_event(session_factory)
        keys: list[str] = []

        def handler(request: httpx.Request) -> httpx.Response:
            keys.append(request.headers["X-Invora-Delivery"])
            return httpx.Response(503)

        worker = make_worker(session_factory, secret_box, handler)
        assert (await worker.run_once()).retried == 1
        # Сдвигаем аренду, чтобы строка снова стала доступна: так же, как это
        # делает сам воркер, планируя повтор.
        async with session_factory() as session:
            delivery = await session.get(WebhookDelivery, delivery_id)
            delivery.next_attempt_at = utcnow() - timedelta(seconds=1)
            await session.commit()

        assert (await worker.run_once()).retried == 1

        assert len(keys) == 2, keys
        assert len(set(keys)) == 1, f"повтор пришёл как новое событие: {keys}"
        assert keys[0] == f"dlv_{delivery_id}", keys[0]

    async def test_attempts_are_exhausted(self, session_factory, secret_box) -> None:
        await seed_merchant(session_factory, secret_box)
        await make_invoice(session_factory)
        delivery_id = await queue_event(session_factory)

        def handler(_request: httpx.Request) -> httpx.Response:
            return httpx.Response(500)

        worker = make_worker(session_factory, secret_box, handler, max_attempts=2)
        assert (await worker.run_once()).retried == 1
        # Сдвигаем аренду, чтобы строка снова стала доступна.
        async with session_factory() as session:
            delivery = await session.get(WebhookDelivery, delivery_id)
            delivery.next_attempt_at = utcnow() - timedelta(seconds=1)
            await session.commit()

        assert (await worker.run_once()).failed == 1
        async with session_factory() as session:
            delivery = await session.get(WebhookDelivery, delivery_id)
            assert delivery.status is DeliveryStatus.FAILED
            assert delivery.attempt == 2

    async def test_missing_secret_fails_without_http(self, session_factory, secret_box) -> None:
        await seed_merchant(session_factory, secret_box, webhook=False)
        await make_invoice(session_factory)
        # Ставим событие в очередь вручную: enqueue требует URL.
        async with session_factory() as session:
            merchant = (await session.execute(select(Merchant))).scalars().one()
            invoice = (await session.execute(select(Invoice))).scalars().one()
            session.add(
                WebhookDelivery(
                    merchant_id=merchant.id,
                    invoice_id=invoice.id,
                    event_type=EVENT_PAYMENT_CONFIRMED,
                    url=WEBHOOK_URL,
                    payload={"invoice_id": invoice.public_id},
                    status=DeliveryStatus.PENDING,
                    attempt=0,
                    next_attempt_at=utcnow(),
                )
            )
            await session.commit()

        calls: list[httpx.Request] = []

        def handler(request: httpx.Request) -> httpx.Response:
            calls.append(request)
            return httpx.Response(200)

        stats = await make_worker(session_factory, secret_box, handler).run_once()

        assert stats.failed == 1
        assert calls == []  # без URL и секрета запрос не должен уходить

    async def test_claim_leases_the_row(self, session_factory, secret_box) -> None:
        """Аренда не даёт второму воркеру взяться за ту же доставку."""
        await seed_merchant(session_factory, secret_box)
        await make_invoice(session_factory)
        await queue_event(session_factory)

        def handler(_request: httpx.Request) -> httpx.Response:
            return httpx.Response(200)

        worker = make_worker(session_factory, secret_box, handler)
        async with session_factory() as session:
            first = await worker.claim(session, utcnow(), 10)
            second = await worker.claim(session, utcnow(), 10)
            await session.commit()

        assert len(first) == 1
        assert second == []
        assert first[0].attempt == 1

    async def test_ssrf_target_fails_immediately(self, session_factory, secret_box) -> None:
        """Вебхук на приватный адрес не отправляется и не повторяется."""
        await seed_merchant(session_factory, secret_box)
        await make_invoice(session_factory)
        await queue_event(session_factory)
        calls: list[httpx.Request] = []

        def handler(request: httpx.Request) -> httpx.Response:
            calls.append(request)
            return httpx.Response(200)

        worker = make_worker(
            session_factory, secret_box, handler, resolver=resolver_returning("127.0.0.1")
        )
        stats = await worker.run_once()

        assert stats.failed == 1
        assert calls == []

    async def test_nothing_due_is_noop(self, session_factory, secret_box) -> None:
        await seed_merchant(session_factory, secret_box)
        await make_invoice(session_factory)
        delivery_id = await queue_event(session_factory)
        async with session_factory() as session:
            delivery = await session.get(WebhookDelivery, delivery_id)
            delivery.next_attempt_at = utcnow() + timedelta(hours=1)
            await session.commit()

        stats = await make_worker(
            session_factory, secret_box, lambda _r: httpx.Response(200)
        ).run_once()

        assert stats.claimed == 0


class TestReaper:
    async def test_expires_overdue_pending_invoice(self, session_factory, secret_box) -> None:
        await seed_merchant(session_factory, secret_box)
        past = datetime.now(timezone.utc) - timedelta(hours=2)
        invoice_id = await make_invoice(session_factory, ttl_seconds=60, now=past)

        result = await InvoiceReaper(session_factory=session_factory).run_once()

        assert result.expired == 1
        assert result.notified == 1
        async with session_factory() as session:
            invoice = await session.get(Invoice, invoice_id)
            assert invoice.status is InvoiceStatus.EXPIRED
            delivery = (await session.execute(select(WebhookDelivery))).scalars().one()
            assert delivery.event_type == EVENT_INVOICE_EXPIRED

    async def test_leaves_active_invoice_alone(self, session_factory, secret_box) -> None:
        await seed_merchant(session_factory, secret_box)
        invoice_id = await make_invoice(session_factory, ttl_seconds=1800)

        result = await InvoiceReaper(session_factory=session_factory).run_once()

        assert result.expired == 0
        async with session_factory() as session:
            invoice = await session.get(Invoice, invoice_id)
            assert invoice.status is InvoiceStatus.PENDING

    async def test_does_not_expire_paid_invoice(self, session_factory, secret_box) -> None:
        """Оплаченный инвойс закрывать нельзя, даже если срок вышел."""
        from invora.services.invoices import transition

        await seed_merchant(session_factory, secret_box)
        past = datetime.now(timezone.utc) - timedelta(hours=2)
        invoice_id = await make_invoice(session_factory, ttl_seconds=60, now=past)
        async with session_factory() as session:
            invoice = await session.get(Invoice, invoice_id)
            await transition(session, invoice, InvoiceStatus.PAID, reason="тест")
            await session.commit()

        result = await InvoiceReaper(session_factory=session_factory).run_once()

        assert result.expired == 0

    async def test_confirming_invoice_is_not_expired(self, session_factory, secret_box) -> None:
        """Платёж получен и ждёт подтверждений — закрывать нечего."""
        from invora.services.invoices import transition

        await seed_merchant(session_factory, secret_box)
        past = datetime.now(timezone.utc) - timedelta(hours=2)
        invoice_id = await make_invoice(session_factory, ttl_seconds=60, now=past)
        async with session_factory() as session:
            invoice = await session.get(Invoice, invoice_id)
            await transition(session, invoice, InvoiceStatus.CONFIRMING, reason="тест")
            await session.commit()

        assert (await InvoiceReaper(session_factory=session_factory).run_once()).expired == 0

    async def test_partial_invoice_respects_grace(self, session_factory, secret_box) -> None:
        """Деньги уже пришли: связь с платежом рвём не сразу."""
        from invora.chains.base import TransferEvent
        from invora.db.models import Wallet
        from invora.services.matching import record_transfer

        await seed_merchant(session_factory, secret_box)
        past = datetime.now(timezone.utc) - timedelta(hours=2)
        invoice_id = await make_invoice(session_factory, ttl_seconds=60, now=past)

        async with session_factory() as session:
            invoice = await session.get(Invoice, invoice_id)
            wallet = (await session.execute(select(Wallet))).scalars().one()
            event = TransferEvent(
                network="tron",
                contract=USDT_CONTRACT,
                from_address=PAYER,
                to_address=USDT_CONTRACT,
                amount_raw=invoice.amount_raw // 2,
                tx_hash="cd" * 32,
                log_index=0,
                block_number=10,
            )
            await record_transfer(
                session, wallet=wallet, event=event, expected_contract=USDT_CONTRACT
            )
            await session.commit()
        async with session_factory() as session:
            assert (await session.get(Invoice, invoice_id)).status is InvoiceStatus.PARTIAL

        reaper = InvoiceReaper(session_factory=session_factory, partial_grace_seconds=86_400)
        assert (await reaper.run_once(now=utcnow())).expired == 0

        later = utcnow() + timedelta(days=2)
        assert (await reaper.run_once(now=later)).expired == 1
