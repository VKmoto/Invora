"""Редирект в кошелёк: подпись токена и настоящий 302.

Проверяется то, ради чего это делалось: схема (`ethereum:`, `solana:`,
`ton://`, `trust://`) не ставится кнопкой Telegram, значит нужен https-адрес,
который уводит в кошелёк. И то, ради чего это делалось безопасно: наш домен
не должен превратиться в открытый редирект на что угодно.
"""

from __future__ import annotations

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from invora.api.routes import go
from invora.core.go_links import GoLinkError, decode_target, encode_target, go_url

SECRET = "тестовый-секрет"
SCHEME_URL = "ethereum:0x55d398326f99059ff775485246999027b3197955@56/transfer?address=0x650b5e446edabad7eba7fa7bb2f6119b2630bfbb&uint256=1"


class TestToken:
    def test_roundtrip(self) -> None:
        token = encode_target(SCHEME_URL, secret=SECRET)
        assert decode_target(token, secret=SECRET) == SCHEME_URL

    def test_other_secret_is_rejected(self) -> None:
        token = encode_target(SCHEME_URL, secret=SECRET)
        with pytest.raises(GoLinkError):
            decode_target(token, secret="другой")

    def test_tampered_token_is_rejected(self) -> None:
        token = encode_target(SCHEME_URL, secret=SECRET)
        broken = token[:-3] + ("AAA" if not token.endswith("AAA") else "BBB")
        with pytest.raises(GoLinkError):
            decode_target(broken, secret=SECRET)

    def test_garbage_is_rejected(self) -> None:
        with pytest.raises(GoLinkError):
            decode_target("совсем-не-токен", secret=SECRET)

    def test_http_target_is_not_allowed(self) -> None:
        """Наш домен не должен становиться открытым редиректом."""
        with pytest.raises(GoLinkError):
            encode_target("https://evil.example/phish", secret=SECRET)

    def test_solana_and_trust_and_ton_are_allowed(self) -> None:
        for url in (
            "solana:FP…?amount=1",
            "trust://send?asset=c195&address=T&amount=1",
            "ton://transfer/UQ?amount=1",
        ):
            assert decode_target(encode_target(url, secret=SECRET), secret=SECRET) == url

    def test_go_url_shape(self) -> None:
        url = go_url("https://invora.example/", SCHEME_URL, secret=SECRET)
        assert url.startswith("https://invora.example/go/")
        assert "//go" not in url


class TestEndpoint:
    @staticmethod
    def client(monkeypatch: pytest.MonkeyPatch) -> TestClient:
        # Секрет берётся из настроек сервиса, поэтому в проверке подменяем
        # только его: сам маршрут должен остаться настоящим.
        from types import SimpleNamespace

        monkeypatch.setattr(
            go, "get_settings", lambda: SimpleNamespace(secret_key=SECRET)
        )
        app = FastAPI()
        app.include_router(go.router)
        return TestClient(app)

    def test_valid_token_redirects(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Маршрут отдаёт 302 на схему кошелька.

        Проверяем функцию напрямую: тестовый клиент httpx не умеет разбирать
        `Location` со схемой `ethereum:` (это не URL для него) и падает на
        разборе, хотя сам ответ верный. Уводить проверку в обход этого —
        единственный способ проверить настоящий заголовок.
        """
        import asyncio
        from types import SimpleNamespace

        monkeypatch.setattr(
            go, "get_settings", lambda: SimpleNamespace(secret_key=SECRET)
        )
        token = encode_target(SCHEME_URL, secret=SECRET)

        response = asyncio.run(go.go(token, SimpleNamespace(client=None)))

        assert response.status_code == 302
        assert response.headers["location"] == SCHEME_URL

    def test_broken_token_is_not_a_redirect(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        import asyncio
        from types import SimpleNamespace

        from fastapi import HTTPException

        monkeypatch.setattr(
            go, "get_settings", lambda: SimpleNamespace(secret_key=SECRET)
        )
        with pytest.raises(HTTPException) as caught:
            asyncio.run(go.go("мусор", SimpleNamespace(client=None)))
        assert caught.value.status_code == 404
