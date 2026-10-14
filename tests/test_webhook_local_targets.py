"""Тесты режима разработки для вебхуков.

Режим нужен ровно для одного: провести репетицию с приёмником на `127.0.0.1`.
Без него главную ценность сервиса — доставку подписанного события — нельзя
проверить, не выводя приёмник в интернет.

Обратная сторона у режима серьёзная: он разрешает вебхуки на http и в
локальную сеть, то есть превращает их в инструмент SSRF. Поэтому тесты
проверяют не только «работает в разработке», но и «запрещён в проде».
"""

from __future__ import annotations

import httpx
import pytest

from invora.core.config import Settings
from invora.core.preflight import Level, collect_issues, errors
from invora.core.security import SecretBox
from invora.services.merchants import MerchantError, set_webhook
from invora.webhooks.dispatcher import WebhookDispatcher
from invora.webhooks.ssrf import WebhookUrlRejected, validate_webhook_url

SECRET_KEY = SecretBox.generate_key()
PUBLIC_IP = "93.184.216.34"


def resolver_returning(*addresses: str):
    async def _resolve(_host: str) -> list[str]:
        return list(addresses)

    return _resolve


def settings_for(**overrides) -> Settings:
    base = {
        "secret_key": SECRET_KEY,
        "tron_rpc_urls": ["https://api.trongrid.io"],
    }
    base.update(overrides)
    return Settings(**base)


class TestSsrfDefaultMode:
    """По умолчанию всё как было: только https и только публичные адреса."""

    @pytest.mark.parametrize(
        "url",
        [
            "http://127.0.0.1:9000/hook",
            "https://127.0.0.1/hook",
            "http://localhost:9000/hook",
            "https://localhost/hook",
            "http://192.168.1.10/hook",
            "http://169.254.169.254/latest/meta-data/",
        ],
    )
    async def test_local_targets_rejected(self, url: str) -> None:
        with pytest.raises(WebhookUrlRejected):
            await validate_webhook_url(url, resolver=resolver_returning(PUBLIC_IP))

    async def test_public_https_allowed(self) -> None:
        target = await validate_webhook_url(
            "https://example.com/hook", resolver=resolver_returning(PUBLIC_IP)
        )
        assert target.port == 443
        assert target.resolved_ips == (PUBLIC_IP,)


class TestSsrfLocalMode:
    async def test_loopback_http_allowed(self) -> None:
        target = await validate_webhook_url(
            "http://127.0.0.1:9000/invora/webhook", allow_local=True
        )
        assert target.host == "127.0.0.1"
        assert target.port == 9000

    async def test_localhost_allowed(self) -> None:
        target = await validate_webhook_url(
            "http://localhost:9000/hook",
            resolver=resolver_returning("127.0.0.1"),
            allow_local=True,
        )
        assert target.host == "localhost"

    async def test_private_network_allowed(self) -> None:
        target = await validate_webhook_url(
            "http://192.168.1.10:8080/hook", allow_local=True
        )
        assert target.port == 8080

    async def test_default_http_port_is_eighty(self) -> None:
        target = await validate_webhook_url("http://127.0.0.1/hook", allow_local=True)
        assert target.port == 80

    async def test_unresolvable_local_host_still_accepted(self) -> None:
        """Приёмник может быть ещё не поднят — это не повод отказывать.

        Доставка всё равно перепроверит URL перед каждой попыткой.
        """
        async def failing(_host: str) -> list[str]:
            raise OSError("имя не разрешается")

        target = await validate_webhook_url(
            "http://приёмник.локально:9000/hook",
            resolver=failing,
            allow_local=True,
        )
        assert target.resolved_ips == ()

    async def test_metadata_service_still_rejected(self) -> None:
        """Metadata-сервис облака запрещён при любой конфигурации."""
        with pytest.raises(WebhookUrlRejected):
            await validate_webhook_url(
                "http://metadata.google.internal/computeMetadata/v1/",
                allow_local=True,
            )

    async def test_internal_suffix_still_rejected(self) -> None:
        with pytest.raises(WebhookUrlRejected):
            await validate_webhook_url("http://db.internal:5432/hook", allow_local=True)

    async def test_credentials_in_url_still_rejected(self) -> None:
        with pytest.raises(WebhookUrlRejected):
            await validate_webhook_url(
                "http://user:pass@127.0.0.1:9000/hook", allow_local=True
            )

    async def test_other_schemes_still_rejected(self) -> None:
        for url in ("ftp://127.0.0.1/hook", "file:///etc/passwd", "gopher://127.0.0.1/"):
            with pytest.raises(WebhookUrlRejected):
                await validate_webhook_url(url, allow_local=True)

    async def test_public_https_still_works(self) -> None:
        target = await validate_webhook_url(
            "https://example.com/hook",
            resolver=resolver_returning(PUBLIC_IP),
            allow_local=True,
        )
        assert target.port == 443


class TestPreflight:
    def test_production_with_local_targets_is_error(self) -> None:
        """Иначе одна переменная окружения открыла бы SSRF в проде."""
        settings = settings_for(
            env="production",
            webhook_allow_local_targets=True,
            database_url="postgresql+asyncpg://u:p@db.example.tech:5432/db",
        )
        issues = collect_issues(settings)
        codes = {issue.code for issue in errors(issues)}
        assert "production_with_local_webhooks" in codes

    def test_local_environment_is_clean(self) -> None:
        settings = settings_for(env="local", webhook_allow_local_targets=True)
        assert errors(collect_issues(settings)) == []

    def test_production_without_flag_is_clean(self) -> None:
        settings = settings_for(
            env="production",
            webhook_allow_local_targets=False,
            database_url="postgresql+asyncpg://u:p@db.example.tech:5432/db",
        )
        assert errors(collect_issues(settings)) == []

    def test_message_explains_the_risk(self) -> None:
        settings = settings_for(
            env="production",
            webhook_allow_local_targets=True,
            database_url="postgresql+asyncpg://u:p@db.example.tech:5432/db",
        )
        issue = next(
            item
            for item in collect_issues(settings)
            if item.code == "production_with_local_webhooks"
        )
        assert issue.level is Level.ERROR
        assert "SSRF" in issue.message


class TestDispatcher:
    async def test_delivers_to_local_receiver(self) -> None:
        calls: list[httpx.Request] = []

        def handler(request: httpx.Request) -> httpx.Response:
            calls.append(request)
            return httpx.Response(200, text="ok")

        dispatcher = WebhookDispatcher(
            max_attempts=1,
            allow_local_targets=True,
            transport=httpx.MockTransport(handler),
            resolver=resolver_returning("127.0.0.1"),
        )
        result = await dispatcher.deliver(
            url="http://127.0.0.1:9000/invora/webhook",
            secret="whsec_test",
            event_type="payment.confirmed",
            data={"invoice": "abc"},
        )
        assert result.ok is True
        assert len(calls) == 1

    async def test_rejected_without_the_flag(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:  # pragma: no cover
            raise AssertionError("запрос не должен уйти")

        dispatcher = WebhookDispatcher(
            max_attempts=1,
            transport=httpx.MockTransport(handler),
            resolver=resolver_returning("127.0.0.1"),
        )
        result = await dispatcher.deliver(
            url="http://127.0.0.1:9000/invora/webhook",
            secret="whsec_test",
            event_type="payment.confirmed",
            data={"invoice": "abc"},
        )
        assert result.ok is False
        assert "отклонён" in (result.error or "")

    async def test_retries_against_failing_local_receiver(self) -> None:
        """Ровно то, ради чего режим и нужен: увидеть повторы своими глазами."""
        attempts: list[int] = []

        def handler(request: httpx.Request) -> httpx.Response:
            attempts.append(len(attempts) + 1)
            return httpx.Response(500, text="simulated failure")

        delays: list[float] = []

        async def sleeper(delay: float) -> None:
            delays.append(delay)

        dispatcher = WebhookDispatcher(
            max_attempts=3,
            allow_local_targets=True,
            transport=httpx.MockTransport(handler),
            resolver=resolver_returning("127.0.0.1"),
            sleeper=sleeper,
        )
        result = await dispatcher.deliver(
            url="http://127.0.0.1:9000/invora/webhook",
            secret="whsec_test",
            event_type="payment.confirmed",
            data={"invoice": "abc"},
        )
        assert result.ok is False
        assert result.attempts == 3
        assert len(delays) == 2
        assert result.retryable is True

    async def test_bad_signature_stops_retries(self) -> None:
        """400 не повторяется: получатель ясно сказал, что запрос неверный."""
        attempts: list[int] = []

        def handler(request: httpx.Request) -> httpx.Response:
            attempts.append(1)
            return httpx.Response(400, text="bad signature")

        dispatcher = WebhookDispatcher(
            max_attempts=3,
            allow_local_targets=True,
            transport=httpx.MockTransport(handler),
            resolver=resolver_returning("127.0.0.1"),
        )
        result = await dispatcher.deliver(
            url="http://127.0.0.1:9000/invora/webhook",
            secret="whsec_test",
            event_type="payment.confirmed",
            data={"invoice": "abc"},
        )
        assert result.ok is False
        assert result.attempts == 1
        assert len(attempts) == 1
        assert result.retryable is False


class TestListenerOnRealSocket:
    """Сквозная проверка: настоящий сервер, настоящий диспетчер, настоящая сеть.

    Моки проверяют наши представления о доставке, а не то, что происходит на
    проводе. Именно эта проверка нашла настоящий дефект в приёмнике: он читал
    настройки базового класса, поэтому сверял подпись пустым секретом
    и отвергал правильный запрос.
    """

    @staticmethod
    def _listener(*, secret: str, fail_first: int = 0):
        from http.server import ThreadingHTTPServer
        import threading

        from scripts.webhook_listener import Handler

        # Подкласс с собственными настройками — ровно тот случай, который
        # и был сломан: настройки должны читаться у своего класса.
        configured = type("ConfiguredListener", (Handler,), {})
        configured.secret = secret
        configured.fail_first = fail_first
        configured.received = 0
        configured.verbose = False
        server = ThreadingHTTPServer(("127.0.0.1", 0), configured)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        return server, thread, configured

    @staticmethod
    async def _deliver(url: str, secret: str, *, max_attempts: int = 1, delays=None):
        async def sleeper(delay: float) -> None:
            if delays is not None:
                delays.append(delay)

        dispatcher = WebhookDispatcher(
            max_attempts=max_attempts,
            allow_local_targets=True,
            sleeper=sleeper,
        )
        return await dispatcher.deliver(
            url=url,
            secret=secret,
            event_type="payment.confirmed",
            data={"invoice_id": "inv_test", "amount": "10.000000"},
        )

    async def test_correct_signature_is_accepted(self) -> None:
        secret = "whsec_local_rehearsal_secret"
        server, thread, configured = self._listener(secret=secret)
        thread.start()
        try:
            port = server.server_address[1]
            result = await self._deliver(
                f"http://127.0.0.1:{port}/invora/webhook", secret
            )
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)

        assert result.ok is True
        assert result.status_code == 200
        assert configured.received == 1

    async def test_listener_settings_are_per_instance(self) -> None:
        """Регрессия: настройки экземпляра должны побеждать базовые.

        Раньше приёмник сверял подпись секретом базового класса (пустым),
        и верный запрос получал 400 — а вместе с ним терялась и причина:
        «подпись не совпадает» вместо «секрет не тот».
        """
        from scripts.webhook_listener import Handler

        server, thread, configured = self._listener(secret="правильный-секрет")
        thread.start()
        try:
            port = server.server_address[1]
            # Отправляем с секретом экземпляра — не с базовым пустым.
            result = await self._deliver(
                f"http://127.0.0.1:{port}/invora/webhook", "правильный-секрет"
            )
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)

        assert Handler.secret == ""
        assert result.ok is True

    async def test_wrong_secret_is_rejected_without_retries(self) -> None:
        server, thread, _configured = self._listener(secret="правильный")
        thread.start()
        try:
            port = server.server_address[1]
            delays: list[float] = []
            result = await self._deliver(
                f"http://127.0.0.1:{port}/invora/webhook",
                "неправильный",
                max_attempts=3,
                delays=delays,
            )
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)

        assert result.ok is False
        assert result.status_code == 400
        assert result.attempts == 1
        assert result.retryable is False
        assert delays == []

    async def test_failing_receiver_is_retried_until_success(self) -> None:
        server, thread, configured = self._listener(secret="секрет", fail_first=1)
        thread.start()
        try:
            port = server.server_address[1]
            delays: list[float] = []
            result = await self._deliver(
                f"http://127.0.0.1:{port}/invora/webhook",
                "секрет",
                max_attempts=3,
                delays=delays,
            )
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)

        assert result.ok is True
        assert result.attempts == 2
        assert configured.received == 2
        assert len(delays) == 1
        assert delays[0] > 0


class TestSetWebhook:
    async def test_local_url_accepted_when_enabled(
        self, session, merchant, monkeypatch
    ) -> None:
        monkeypatch.setattr(
            "invora.core.config.get_settings",
            lambda: settings_for(env="local", webhook_allow_local_targets=True),
        )
        setup = await set_webhook(
            session,
            merchant,
            url="http://127.0.0.1:9000/invora/webhook",
            secret_box=SecretBox(SECRET_KEY),
        )
        assert setup is not None
        assert merchant.webhook_url == "http://127.0.0.1:9000/invora/webhook"
        assert setup.secret  # секрет выдан вместе с URL

    async def test_local_url_rejected_by_default(
        self, session, merchant, monkeypatch
    ) -> None:
        monkeypatch.setattr(
            "invora.core.config.get_settings",
            lambda: settings_for(env="local", webhook_allow_local_targets=False),
        )
        with pytest.raises(MerchantError, match="отклонён"):
            await set_webhook(
                session,
                merchant,
                url="http://127.0.0.1:9000/invora/webhook",
                secret_box=SecretBox(SECRET_KEY),
            )

    async def test_public_url_still_accepted(self, session, merchant, monkeypatch) -> None:
        monkeypatch.setattr(
            "invora.core.config.get_settings",
            lambda: settings_for(env="local", webhook_allow_local_targets=True),
        )
        setup = await set_webhook(
            session,
            merchant,
            url="https://bot.example.com/invora/webhook",
            secret_box=SecretBox(SECRET_KEY),
            resolver=resolver_returning(PUBLIC_IP),
        )
        assert setup is not None
