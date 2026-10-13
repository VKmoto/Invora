"""Диспетчер вебхуков: подпись, повторы, отсутствие редиректов, SSRF.

Транспорт, резолвер и sleep инъектируются, поэтому тесты не ходят в сеть
и не ждут реальных задержек.
"""

from __future__ import annotations

import httpx
import pytest

from invora.core.security import verify_webhook
from invora.webhooks.dispatcher import WebhookDispatcher

PUBLIC_IP = "93.184.216.34"
SECRET = "whsec_test"


def resolver_returning(*addresses: str):
    async def _resolve(_host: str) -> list[str]:
        return list(addresses)

    return _resolve


def make_dispatcher(handler, *, max_attempts: int = 3, delays: list[float] | None = None,
                    resolver=None, max_response_bytes: int = 65536) -> WebhookDispatcher:
    recorded = delays if delays is not None else []

    async def sleeper(delay: float) -> None:
        recorded.append(delay)

    return WebhookDispatcher(
        max_attempts=max_attempts,
        transport=httpx.MockTransport(handler),
        sleeper=sleeper,
        resolver=resolver or resolver_returning(PUBLIC_IP),
        max_response_bytes=max_response_bytes,
    )


class TestSuccess:
    async def test_two_hundred_delivers_once(self) -> None:
        calls: list[httpx.Request] = []

        def handler(request: httpx.Request) -> httpx.Response:
            calls.append(request)
            return httpx.Response(200, json={"ok": True})

        delays: list[float] = []
        result = await make_dispatcher(handler, delays=delays).deliver(
            url="https://example.com/hook",
            secret=SECRET,
            event_type="payment.confirmed",
            data={"invoice": "abc"},
        )
        assert result.ok is True
        assert result.attempts == 1
        assert result.status_code == 200
        assert delays == []  # успех с первой попытки — ждать нечего
        assert len(calls) == 1

    async def test_signature_header_verifies_against_sent_body(self) -> None:
        captured: list[httpx.Request] = []

        def handler(request: httpx.Request) -> httpx.Response:
            captured.append(request)
            return httpx.Response(200)

        await make_dispatcher(handler).deliver(
            url="https://example.com/hook",
            secret=SECRET,
            event_type="payment.confirmed",
            data={"amount_raw": 10004271},
        )
        request = captured[0]
        body = request.content
        header = request.headers["X-Invora-Signature"]
        assert verify_webhook(SECRET, body, header) is True
        assert request.headers["X-Invora-Event"] == "payment.confirmed"
        assert request.headers["X-Invora-Delivery"]

    async def test_envelope_is_deterministic(self) -> None:
        dispatcher = make_dispatcher(lambda _r: httpx.Response(200))
        first = dispatcher.build_envelope("e", {"b": 1, "a": 2})
        second = dispatcher.build_envelope("e", {"a": 2, "b": 1})
        assert first == second  # порядок ключей не должен влиять на подпись

    async def test_non_ascii_payload_is_not_escaped(self) -> None:
        dispatcher = make_dispatcher(lambda _r: httpx.Response(200))
        body = dispatcher.build_envelope("e", {"name": "Платёж"})
        assert "Платёж".encode("utf-8") in body


class TestNoRetryOnClientError:
    @pytest.mark.parametrize("status", [400, 401, 403, 404, 422])
    async def test_4xx_is_not_retried(self, status: int) -> None:
        calls: list[httpx.Request] = []

        def handler(request: httpx.Request) -> httpx.Response:
            calls.append(request)
            return httpx.Response(status, text="bad request")

        delays: list[float] = []
        result = await make_dispatcher(handler, delays=delays).deliver(
            url="https://example.com/hook", secret=SECRET, event_type="e", data={}
        )
        assert result.ok is False
        assert result.attempts == 1
        assert len(calls) == 1
        assert delays == []
        assert "повтор не нужен" in (result.error or "")

    async def test_redirect_is_not_followed(self) -> None:
        # Следование редиректу обошло бы SSRF-проверку: 302 на 127.0.0.1.
        calls: list[httpx.Request] = []

        def handler(request: httpx.Request) -> httpx.Response:
            calls.append(request)
            return httpx.Response(302, headers={"Location": "https://127.0.0.1/hook"})

        result = await make_dispatcher(handler).deliver(
            url="https://example.com/hook", secret=SECRET, event_type="e", data={}
        )
        assert result.ok is False
        assert len(calls) == 1
        assert result.status_code == 302


class TestRetry:
    async def test_retries_on_5xx_then_succeeds(self) -> None:
        statuses = [500, 503, 200]

        def handler(_request: httpx.Request) -> httpx.Response:
            return httpx.Response(statuses.pop(0))

        delays: list[float] = []
        result = await make_dispatcher(handler, delays=delays).deliver(
            url="https://example.com/hook", secret=SECRET, event_type="e", data={}
        )
        assert result.ok is True
        assert result.attempts == 3
        assert len(delays) == 2

    async def test_retries_on_429(self) -> None:
        statuses = [429, 200]

        def handler(_request: httpx.Request) -> httpx.Response:
            return httpx.Response(statuses.pop(0))

        result = await make_dispatcher(handler).deliver(
            url="https://example.com/hook", secret=SECRET, event_type="e", data={}
        )
        assert result.ok is True

    async def test_exhausts_attempts(self) -> None:
        calls: list[httpx.Request] = []

        def handler(request: httpx.Request) -> httpx.Response:
            calls.append(request)
            return httpx.Response(503)

        delays: list[float] = []
        result = await make_dispatcher(handler, delays=delays).deliver(
            url="https://example.com/hook", secret=SECRET, event_type="e", data={}
        )
        assert result.ok is False
        assert result.attempts == 3
        assert len(calls) == 3
        assert result.should_mark_failed is True
        assert result.status_code == 503

    async def test_retries_on_network_error(self) -> None:
        calls: list[httpx.Request] = []

        def handler(request: httpx.Request) -> httpx.Response:
            calls.append(request)
            raise httpx.ConnectError("соединение отклонено", request=request)

        result = await make_dispatcher(handler).deliver(
            url="https://example.com/hook", secret=SECRET, event_type="e", data={}
        )
        assert result.ok is False
        assert result.attempts == 3
        assert len(calls) == 3
        assert "сетевая ошибка" in (result.error or "")

    async def test_backoff_grows(self) -> None:
        delays: list[float] = []

        def handler(_request: httpx.Request) -> httpx.Response:
            return httpx.Response(503)

        await make_dispatcher(handler, delays=delays).deliver(
            url="https://example.com/hook", secret=SECRET, event_type="e", data={}
        )
        assert len(delays) == 2
        assert delays[1] > delays[0]  # экспоненциальный рост

    async def test_backoff_has_jitter(self) -> None:
        seen: list[float] = []
        for _ in range(8):
            delays: list[float] = []

            def handler(_request: httpx.Request) -> httpx.Response:
                return httpx.Response(503)

            await make_dispatcher(handler, delays=delays).deliver(
                url="https://example.com/hook", secret=SECRET, event_type="e", data={}
            )
            seen.append(delays[0])
        # Без разброса все воркеры били бы по упавшему получателю синхронно.
        assert len(set(seen)) > 1


class TestSsrfInDispatcher:
    async def test_private_target_rejected_without_request(self) -> None:
        calls: list[httpx.Request] = []

        def handler(request: httpx.Request) -> httpx.Response:
            calls.append(request)
            return httpx.Response(200)

        dispatcher = make_dispatcher(handler, resolver=resolver_returning("127.0.0.1"))
        result = await dispatcher.deliver(
            url="https://internal.example/hook", secret=SECRET, event_type="e", data={}
        )
        assert result.ok is False
        assert result.attempts == 1
        assert calls == []  # запрос не должен уйти вообще

    async def test_http_scheme_rejected(self) -> None:
        dispatcher = make_dispatcher(lambda _r: httpx.Response(200))
        result = await dispatcher.deliver(
            url="http://example.com/hook", secret=SECRET, event_type="e", data={}
        )
        assert result.ok is False
        assert "URL отклонён" in (result.error or "")


class TestResponseHandling:
    async def test_large_response_is_capped(self) -> None:
        big = "x" * 500_000

        def handler(_request: httpx.Request) -> httpx.Response:
            return httpx.Response(400, text=big)

        result = await make_dispatcher(handler).deliver(
            url="https://example.com/hook", secret=SECRET, event_type="e", data={}
        )
        assert result.response_snippet is not None
        assert len(result.response_snippet) <= 1024

    async def test_delivery_id_is_stable_across_attempts(self) -> None:
        seen: list[str] = []

        def handler(request: httpx.Request) -> httpx.Response:
            seen.append(request.headers["X-Invora-Delivery"])
            return httpx.Response(503)

        result = await make_dispatcher(handler).deliver(
            url="https://example.com/hook", secret=SECRET, event_type="e", data={}
        )
        # Получатель должен уметь дедуплицировать повторы одного события.
        assert len(set(seen)) == 1
        assert seen[0] == result.delivery_id
