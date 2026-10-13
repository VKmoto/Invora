"""Тесты SDK: форвард платежей в звёздах из бота мерчанта.

Главное свойство: сбой отправки в Invora **не должен** ломать бота мерчанта —
пользователь уже заплатил, и падать в его глазах нельзя.
"""

from __future__ import annotations

import json
import pathlib
from types import SimpleNamespace

import httpx
import pytest

from invora.sdk import StarsReporter, report_stars_payment, report_stars_refund

API_BASE = "https://api.invora.test"
API_KEY = "inv_live_test_key"

#: Путь считается от файла теста, а не от рабочего каталога.
SDK_SOURCE = (
    pathlib.Path(__file__).resolve().parents[1] / "src" / "invora" / "sdk" / "stars.py"
)


def payment_object(**overrides):
    """Заглушка `aiogram.types.SuccessfulPayment` — SDK работает по протоколу."""
    fields = {
        "telegram_payment_charge_id": "charge-42",
        "provider_payment_charge_id": "provider-1",
        "total_amount": 100,
        "currency": "XTR",
        "invoice_payload": "order-7",
    }
    fields.update(overrides)
    return SimpleNamespace(**fields)


def make_reporter(handler, **kwargs) -> StarsReporter:
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return StarsReporter(
        api_base_url=API_BASE, api_key=API_KEY, client=client, **kwargs
    )


class TestReport:
    async def test_sends_expected_body(self) -> None:
        captured: list[httpx.Request] = []

        def handler(request: httpx.Request) -> httpx.Response:
            captured.append(request)
            return httpx.Response(200, json={"created": True, "payment": {"id": 1}})

        result = await make_reporter(handler).report(
            payment_object(), telegram_user_id=777
        )

        request = captured[0]
        assert request.url.path == "/v1/stars/payments"
        assert request.headers["Authorization"] == f"Bearer {API_KEY}"
        body = json.loads(request.content)
        assert body == {
            "telegram_payment_charge_id": "charge-42",
            "provider_payment_charge_id": "provider-1",
            "amount": 100,
            "currency": "XTR",
            "payload": "order-7",
            "telegram_user_id": 777,
        }
        assert result == {"created": True, "payment": {"id": 1}}

    async def test_empty_invoice_payload_becomes_none(self) -> None:
        """У платежей без payload не должно уходить пустое поле."""
        captured: list[httpx.Request] = []

        def handler(request: httpx.Request) -> httpx.Response:
            captured.append(request)
            return httpx.Response(200, json={})

        await make_reporter(handler).report(payment_object(invoice_payload=""))
        assert json.loads(captured[0].content)["payload"] is None

    async def test_paid_at_is_forwarded(self) -> None:
        captured: list[httpx.Request] = []

        def handler(request: httpx.Request) -> httpx.Response:
            captured.append(request)
            return httpx.Response(200, json={})

        await make_reporter(handler).report(
            payment_object(), paid_at="2026-01-15T12:00:00+00:00"
        )
        assert json.loads(captured[0].content)["paid_at"] == "2026-01-15T12:00:00+00:00"

    async def test_base_url_trailing_slash_tolerated(self) -> None:
        captured: list[httpx.Request] = []

        def handler(request: httpx.Request) -> httpx.Response:
            captured.append(request)
            return httpx.Response(200, json={})

        client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        reporter = StarsReporter(
            api_base_url=API_BASE + "/", api_key=API_KEY, client=client
        )
        await reporter.report(payment_object())
        assert captured[0].url.path == "/v1/stars/payments"


class TestFailureDoesNotBreakMerchantBot:
    async def test_http_error_is_swallowed(self, caplog) -> None:
        def handler(_request: httpx.Request) -> httpx.Response:
            return httpx.Response(500, text="внутренняя ошибка")

        with caplog.at_level("ERROR"):
            result = await make_reporter(handler).report(payment_object())

        assert result is None
        assert any("500" in record.message for record in caplog.records)

    async def test_network_error_is_swallowed(self, caplog) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError("сеть недоступна", request=request)

        with caplog.at_level("ERROR"):
            result = await make_reporter(handler).report(payment_object())

        assert result is None
        assert any("недоступна" in record.message for record in caplog.records)

    async def test_garbage_response_is_swallowed(self, caplog) -> None:
        def handler(_request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, text="не json")

        with caplog.at_level("ERROR"):
            result = await make_reporter(handler).report(payment_object())

        assert result is None
        assert any("не разобран" in record.message for record in caplog.records)

    async def test_strict_mode_raises(self) -> None:
        def handler(_request: httpx.Request) -> httpx.Response:
            return httpx.Response(400, text="плохой запрос")

        with pytest.raises(RuntimeError, match="400"):
            await make_reporter(handler, strict=True).report(payment_object())

    async def test_strict_mode_returns_on_success(self) -> None:
        def handler(_request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, json={"created": True})

        result = await make_reporter(handler, strict=True).report(payment_object())
        assert result == {"created": True}


class TestRefund:
    async def test_posts_to_refund_endpoint(self) -> None:
        captured: list[httpx.Request] = []

        def handler(request: httpx.Request) -> httpx.Response:
            captured.append(request)
            return httpx.Response(200, json={"refunded": True})

        result = await make_reporter(handler).report_refund("charge-42")

        assert captured[0].url.path == "/v1/stars/refunds"
        assert json.loads(captured[0].content) == {
            "telegram_payment_charge_id": "charge-42"
        }
        assert result == {"refunded": True}

    async def test_failure_is_swallowed(self) -> None:
        def handler(_request: httpx.Request) -> httpx.Response:
            return httpx.Response(404, text="не найден")

        assert await make_reporter(handler).report_refund("нет") is None


class TestSdkStaysStandalone:
    """SDK не должен тянуть в бота мерчанта наш стек.

    Мерчанту нужен один HTTP-хелпер, а не fastapi, sqlalchemy и alembic.
    Пока SDK лежит в том же пакете, минимальная гарантия — отсутствие
    внутренних импортов: тогда файл можно просто скопировать в свой проект.
    """

    def _imports(self) -> set[str]:
        """Имена импортируемых модулей по AST.

        По тексту строк проверять нельзя: пример использования в docstring
        выглядит как `from invora.sdk import StarsReporter`, хотя импортом
        не является.
        """
        import ast

        tree = ast.parse(SDK_SOURCE.read_text(encoding="utf-8"))
        modules: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                modules.update(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                modules.add(node.module)
        return modules

    def test_no_internal_imports(self) -> None:
        offenders = sorted(
            name for name in self._imports() if name.split(".")[0] == "invora"
        )
        assert offenders == [], f"SDK потянул внутренние зависимости: {offenders}"

    def test_only_httpx_is_third_party(self) -> None:
        import sys

        roots = {name.split(".")[0] for name in self._imports()}
        third_party = {name for name in roots if name not in sys.stdlib_module_names}
        assert third_party == {"httpx"}, f"лишние зависимости SDK: {third_party}"


class TestConvenienceFunctions:
    async def test_report_stars_payment_creates_reporter(self, monkeypatch) -> None:
        captured: list[httpx.Request] = []

        def handler(request: httpx.Request) -> httpx.Response:
            captured.append(request)
            return httpx.Response(200, json={"created": True})

        transport = httpx.MockTransport(handler)
        real_client = httpx.AsyncClient

        monkeypatch.setattr(
            httpx,
            "AsyncClient",
            lambda **kwargs: real_client(transport=transport, **kwargs),
        )

        result = await report_stars_payment(
            payment_object(), api_base_url=API_BASE, api_key=API_KEY
        )

        assert result == {"created": True}
        assert captured[0].url.path == "/v1/stars/payments"

    async def test_report_stars_refund_creates_reporter(self, monkeypatch) -> None:
        captured: list[httpx.Request] = []

        def handler(request: httpx.Request) -> httpx.Response:
            captured.append(request)
            return httpx.Response(200, json={"refunded": True})

        transport = httpx.MockTransport(handler)
        real_client = httpx.AsyncClient

        monkeypatch.setattr(
            httpx,
            "AsyncClient",
            lambda **kwargs: real_client(transport=transport, **kwargs),
        )

        await report_stars_refund("charge-42", api_base_url=API_BASE, api_key=API_KEY)
        assert captured[0].url.path == "/v1/stars/refunds"
