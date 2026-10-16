"""Тесты уведомлений мерчанту.

Смысл механизма: если вебхук сломан, мерчант должен узнать об этом от нас,
а не от клиента, который не получил доступ. Поэтому проверяется и постановка
в очередь при провале доставки, и сама отправка с повторами.
"""

from __future__ import annotations

import json

import httpx
import pytest
from sqlalchemy import select

from invora.core.config import Settings
from invora.core.security import generate_webhook_secret
from invora.db.models import (
    DeliveryStatus,
    MerchantNotification,
    NotificationStatus,
    WebhookDelivery,
    utcnow,
)
from invora.services.notifications import (
    KIND_WEBHOOK_FAILED,
    notify,
    notify_webhook_failed,
    pending_notifications,
)
from invora.workers.notifier import TelegramNotifier
from invora.workers.main import build_plan

BOT_TOKEN = "123456:TESTTOKEN"
PUBLIC_IP = "93.184.216.34"
WEBHOOK_URL = "https://bot.example.com/invora/webhook"


def resolver_returning(*addresses: str):
    async def _resolve(_host: str) -> list[str]:
        return list(addresses)

    return _resolve


def make_transport(handler) -> httpx.MockTransport:
    return httpx.MockTransport(handler)


def make_notifier(factory, handler, **kwargs) -> TelegramNotifier:
    return TelegramNotifier(
        session_factory=factory,
        token=BOT_TOKEN,
        transport=make_transport(handler),
        **kwargs,
    )


async def seed_merchant(factory, secret_box) -> int:
    from invora.db.models import Merchant

    async with factory() as session:
        merchant = Merchant(
            telegram_id=800_001,
            title="Бот",
            webhook_url=WEBHOOK_URL,
            webhook_secret_enc=secret_box.encrypt(generate_webhook_secret()),
        )
        session.add(merchant)
        await session.commit()
        return merchant.id


class TestNotifyService:
    async def test_creates_notification(self, session, merchant) -> None:
        row = await notify(
            session, merchant=merchant, kind="test", text="привет", dedup_key="k1"
        )
        assert row is not None
        assert row.status is NotificationStatus.PENDING
        assert row.attempts == 0

    async def test_dedup_key_prevents_second_message(self, session, merchant) -> None:
        first = await notify(session, merchant=merchant, kind="test", text="a", dedup_key="k1")
        second = await notify(session, merchant=merchant, kind="test", text="b", dedup_key="k1")

        assert first is not None
        assert second is None
        stored = (await session.execute(select(MerchantNotification))).scalars().all()
        assert len(stored) == 1
        assert stored[0].text == "a"

    async def test_without_dedup_key_always_creates(self, session, merchant) -> None:
        await notify(session, merchant=merchant, kind="test", text="a")
        await notify(session, merchant=merchant, kind="test", text="b")
        stored = (await session.execute(select(MerchantNotification))).scalars().all()
        assert len(stored) == 2

    async def test_webhook_failed_message_explains_impact(self, session, merchant) -> None:
        # Язык мерчанта известен — значит уведомление идёт по-русски. Без него
        # (мерчант ещё не писал боту) берётся английский: показывать русский
        # по догадке нельзя, см. `services.notifications`.
        merchant.language = "ru"
        await session.flush()
        delivery = WebhookDelivery(
            merchant_id=merchant.id,
            event_type="payment.confirmed",
            url=WEBHOOK_URL,
            payload={},
            status=DeliveryStatus.FAILED,
            attempt=3,
            next_attempt_at=utcnow(),
            error="получатель ответил 500",
        )
        session.add(delivery)
        await session.flush()

        row = await notify_webhook_failed(session, merchant=merchant, delivery=delivery)

        assert row is not None
        assert row.kind == KIND_WEBHOOK_FAILED
        assert row.dedup_key == f"webhook_failed:{delivery.id}"
        assert "не доставлено" in row.text
        assert "получатель ответил 500" in row.text

    async def test_english_merchant_gets_english(self, session, merchant) -> None:
        """Уведомление воркера идёт на языке, который запомнил бот."""
        merchant.language = "en"
        await session.flush()
        delivery = WebhookDelivery(
            merchant_id=merchant.id,
            event_type="payment.confirmed",
            url=WEBHOOK_URL,
            payload={},
            status=DeliveryStatus.FAILED,
            attempt=3,
            next_attempt_at=utcnow(),
            error="receiver answered 500",
        )
        session.add(delivery)
        await session.flush()

        row = await notify_webhook_failed(session, merchant=merchant, delivery=delivery)

        assert row is not None
        assert "not delivered" in row.text
        assert "не доставлено" not in row.text

    async def test_unknown_language_falls_back_to_english(self, session, merchant) -> None:
        """Пустой язык — «неизвестен»: русский по догадке показывать нельзя."""
        merchant.language = None
        await session.flush()
        delivery = WebhookDelivery(
            merchant_id=merchant.id,
            event_type="payment.confirmed",
            url=WEBHOOK_URL,
            payload={},
            status=DeliveryStatus.FAILED,
            attempt=1,
            next_attempt_at=utcnow(),
        )
        session.add(delivery)
        await session.flush()

        row = await notify_webhook_failed(session, merchant=merchant, delivery=delivery)

        assert row is not None and "not delivered" in row.text

    async def test_repeat_failure_does_not_spam(self, session, merchant) -> None:
        delivery = WebhookDelivery(
            merchant_id=merchant.id,
            event_type="payment.confirmed",
            url=WEBHOOK_URL,
            payload={},
            status=DeliveryStatus.FAILED,
            attempt=3,
            next_attempt_at=utcnow(),
            error="ошибка",
        )
        session.add(delivery)
        await session.flush()

        await notify_webhook_failed(session, merchant=merchant, delivery=delivery)
        again = await notify_webhook_failed(session, merchant=merchant, delivery=delivery)
        assert again is None

    async def test_html_is_escaped(self, session, merchant) -> None:
        """Ошибка может содержать угловые скобки — сообщение шлётся как HTML."""
        delivery = WebhookDelivery(
            merchant_id=merchant.id,
            event_type="payment.confirmed",
            url="https://a.example/<script>",
            payload={},
            status=DeliveryStatus.FAILED,
            attempt=1,
            next_attempt_at=utcnow(),
            error="<b>сломалось</b>",
        )
        session.add(delivery)
        await session.flush()

        row = await notify_webhook_failed(session, merchant=merchant, delivery=delivery)
        assert row is not None
        assert "<script>" not in row.text
        assert "&lt;script&gt;" in row.text
        assert "<b>сломалось</b>" not in row.text

    async def test_pending_list_is_newest_first(self, session, merchant) -> None:
        await notify(session, merchant=merchant, kind="a", text="первое")
        await notify(session, merchant=merchant, kind="b", text="второе")
        listed = await pending_notifications(session, merchant)
        assert [item.text for item in listed] == ["второе", "первое"]


class TestNotifierWorker:
    async def test_sends_message(self, session_factory, secret_box) -> None:
        merchant_id = await seed_merchant(session_factory, secret_box)
        async with session_factory() as session:
            from invora.db.models import Merchant

            merchant = await session.get(Merchant, merchant_id)
            await notify(session, merchant=merchant, kind="test", text="привет")
            await session.commit()

        captured: list[httpx.Request] = []

        def handler(request: httpx.Request) -> httpx.Response:
            captured.append(request)
            return httpx.Response(200, json={"ok": True})

        stats = await make_notifier(session_factory, handler).run_once()

        assert stats.sent == 1
        request = captured[0]
        assert BOT_TOKEN in str(request.url)
        assert request.url.path.endswith("/sendMessage")
        body = json.loads(request.content)
        assert body["chat_id"] == 800_001
        assert body["text"] == "привет"
        assert body["parse_mode"] == "HTML"

        async with session_factory() as session:
            row = (await session.execute(select(MerchantNotification))).scalars().one()
            assert row.status is NotificationStatus.SENT
            assert row.sent_at is not None
            assert row.attempts == 1

    async def test_server_error_schedules_retry(self, session_factory, secret_box) -> None:
        merchant_id = await seed_merchant(session_factory, secret_box)
        async with session_factory() as session:
            from invora.db.models import Merchant

            merchant = await session.get(Merchant, merchant_id)
            await notify(session, merchant=merchant, kind="test", text="привет")
            await session.commit()

        def handler(_request: httpx.Request) -> httpx.Response:
            return httpx.Response(500, json={"description": "внутренняя ошибка"})

        stats = await make_notifier(session_factory, handler).run_once()

        assert stats.retried == 1
        async with session_factory() as session:
            row = (await session.execute(select(MerchantNotification))).scalars().one()
            assert row.status is NotificationStatus.PENDING
            assert row.next_attempt_at > utcnow()
            assert "500" in (row.error or "")

    async def test_blocked_bot_is_permanent_failure(self, session_factory, secret_box) -> None:
        """403 значит «мерчант заблокировал бота» — повторять бессмысленно."""
        merchant_id = await seed_merchant(session_factory, secret_box)
        async with session_factory() as session:
            from invora.db.models import Merchant

            merchant = await session.get(Merchant, merchant_id)
            await notify(session, merchant=merchant, kind="test", text="привет")
            await session.commit()

        calls: list[httpx.Request] = []

        def handler(request: httpx.Request) -> httpx.Response:
            calls.append(request)
            return httpx.Response(403, json={"description": "bot was blocked by the user"})

        stats = await make_notifier(session_factory, handler, max_attempts=5).run_once()

        assert stats.failed == 1
        assert len(calls) == 1  # повторов не было несмотря на запас попыток
        async with session_factory() as session:
            row = (await session.execute(select(MerchantNotification))).scalars().one()
            assert row.status is NotificationStatus.FAILED

    async def test_rate_limit_delay_is_respected(self, session_factory, secret_box) -> None:
        merchant_id = await seed_merchant(session_factory, secret_box)
        async with session_factory() as session:
            from invora.db.models import Merchant

            merchant = await session.get(Merchant, merchant_id)
            await notify(session, merchant=merchant, kind="test", text="привет")
            await session.commit()

        def handler(_request: httpx.Request) -> httpx.Response:
            return httpx.Response(
                429,
                json={
                    "description": "Too Many Requests",
                    "parameters": {"retry_after": 42},
                },
            )

        before = utcnow()
        stats = await make_notifier(session_factory, handler).run_once()

        assert stats.retried == 1
        async with session_factory() as session:
            row = (await session.execute(select(MerchantNotification))).scalars().one()
            # Telegram сам сказал, сколько ждать: спорить с ним не нужно.
            delta = (row.next_attempt_at - before).total_seconds()
            assert 40 <= delta <= 46

    async def test_attempts_are_exhausted(self, session_factory, secret_box) -> None:
        merchant_id = await seed_merchant(session_factory, secret_box)
        async with session_factory() as session:
            from invora.db.models import Merchant

            merchant = await session.get(Merchant, merchant_id)
            await notify(session, merchant=merchant, kind="test", text="привет")
            await session.commit()

        def handler(_request: httpx.Request) -> httpx.Response:
            return httpx.Response(500)

        notifier = make_notifier(session_factory, handler, max_attempts=2)
        assert (await notifier.run_once()).retried == 1

        async with session_factory() as session:
            row = (await session.execute(select(MerchantNotification))).scalars().one()
            row.next_attempt_at = utcnow()
            await session.commit()

        assert (await notifier.run_once()).failed == 1

    async def test_network_error_is_retried(self, session_factory, secret_box) -> None:
        merchant_id = await seed_merchant(session_factory, secret_box)
        async with session_factory() as session:
            from invora.db.models import Merchant

            merchant = await session.get(Merchant, merchant_id)
            await notify(session, merchant=merchant, kind="test", text="привет")
            await session.commit()

        def handler(request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError("сеть недоступна", request=request)

        stats = await make_notifier(session_factory, handler).run_once()
        assert stats.retried == 1

    async def test_without_token_nothing_happens(self, session_factory, secret_box) -> None:
        merchant_id = await seed_merchant(session_factory, secret_box)
        async with session_factory() as session:
            from invora.db.models import Merchant

            merchant = await session.get(Merchant, merchant_id)
            await notify(session, merchant=merchant, kind="test", text="привет")
            await session.commit()

        notifier = TelegramNotifier(session_factory=session_factory, token="")
        stats = await notifier.run_once()

        assert stats.claimed == 0
        async with session_factory() as session:
            row = (await session.execute(select(MerchantNotification))).scalars().one()
            assert row.status is NotificationStatus.PENDING  # не потеряно

    async def test_lease_prevents_double_claim(self, session_factory, secret_box) -> None:
        merchant_id = await seed_merchant(session_factory, secret_box)
        async with session_factory() as session:
            from invora.db.models import Merchant

            merchant = await session.get(Merchant, merchant_id)
            await notify(session, merchant=merchant, kind="test", text="привет")
            await session.commit()

        notifier = make_notifier(session_factory, lambda _r: httpx.Response(200))
        async with session_factory() as session:
            first = await notifier.claim(session, utcnow(), 10)
            second = await notifier.claim(session, utcnow(), 10)
            await session.commit()

        assert len(first) == 1
        assert second == []
        assert first[0].attempts == 1


class TestDeliveryWorkerHook:
    async def _queue_delivery(self, session, merchant) -> WebhookDelivery:
        delivery = WebhookDelivery(
            merchant_id=merchant.id,
            event_type="payment.confirmed",
            url=WEBHOOK_URL,
            payload={"invoice_id": "x"},
            status=DeliveryStatus.PENDING,
            attempt=0,
            next_attempt_at=utcnow(),
        )
        session.add(delivery)
        await session.flush()
        return delivery

    async def test_final_failure_notifies_merchant(
        self, session, merchant_with_webhook, secret_box
    ) -> None:
        from invora.webhooks.dispatcher import WebhookDispatcher
        from invora.workers.delivery import WebhookDeliveryWorker

        merchant, _secret = merchant_with_webhook
        await self._queue_delivery(session, merchant)
        await session.commit()

        async def sleeper(_delay: float) -> None:
            return None

        dispatcher = WebhookDispatcher(
            max_attempts=1,
            transport=httpx.MockTransport(lambda _r: httpx.Response(500)),
            sleeper=sleeper,
            resolver=resolver_returning(PUBLIC_IP),
        )

        class _Factory:
            """Фабрика, отдающая уже открытую сессию: так проверяется связка."""

            def __call__(self):
                return _SessionContext(session)

        worker = WebhookDeliveryWorker(
            session_factory=_Factory(),  # type: ignore[arg-type]
            dispatcher=dispatcher,
            secret_box=secret_box,
            max_attempts=1,
        )
        stats = await worker.run_once()

        assert stats.failed == 1
        notifications = (
            (await session.execute(select(MerchantNotification))).scalars().all()
        )
        assert len(notifications) == 1
        assert notifications[0].kind == KIND_WEBHOOK_FAILED

    async def test_missing_url_does_not_notify(
        self, session, merchant_with_webhook, secret_box
    ) -> None:
        """Если мерчант сам не настроил приём, сообщать ему не о чем."""
        from invora.webhooks.dispatcher import WebhookDispatcher
        from invora.workers.delivery import WebhookDeliveryWorker

        merchant, _secret = merchant_with_webhook
        merchant.webhook_url = None
        await self._queue_delivery(session, merchant)
        await session.commit()

        dispatcher = WebhookDispatcher(
            max_attempts=1,
            transport=httpx.MockTransport(lambda _r: httpx.Response(200)),
        )

        class _Factory:
            def __call__(self):
                return _SessionContext(session)

        worker = WebhookDeliveryWorker(
            session_factory=_Factory(),  # type: ignore[arg-type]
            dispatcher=dispatcher,
            secret_box=secret_box,
            max_attempts=1,
        )
        stats = await worker.run_once()

        assert stats.failed == 1
        assert (await session.execute(select(MerchantNotification))).scalars().all() == []


class _SessionContext:
    """Обёртка, отдающая уже открытую сессию как асинхронный контекст."""

    def __init__(self, session) -> None:
        self._session = session

    async def __aenter__(self):
        return self._session

    async def __aexit__(self, *exc_info) -> bool:
        return False


class TestPlanWiring:
    def test_notifier_enabled_with_token(self) -> None:
        settings = Settings(secret_key="", telegram_bot_token=BOT_TOKEN)
        names = [name for name, _, _ in build_plan(settings, session_factory=None)]
        assert "notifier" in names

    def test_notifier_absent_without_token(self) -> None:
        settings = Settings(secret_key="", telegram_bot_token="")
        names = [name for name, _, _ in build_plan(settings, session_factory=None)]
        assert "notifier" not in names
