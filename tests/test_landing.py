"""Тесты лендинга.

Лендинг отдаётся тем же приложением, что и API: отдельного деплоя нет. Поэтому
здесь проверяется и то, что страница открывается, и то, что она не ломает API.
Главная проверка — отсутствие неподставленных плейсхолдеров: иначе на странице
оказался бы текст `{{ bot_url }}`.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from invora.api.app import create_app
from invora.api.landing import DEFAULT_NOTE, PLACEHOLDERS, render_landing, static_dir
from invora.core.config import Settings

KEY_PHRASES = (
    "Некастодиальный",
    "не храним приватные ключи",
    "Нет KYC",
    "Как подключить",
    "Частые вопросы",
)


@pytest.fixture
def client() -> TestClient:
    """Клиент с запущенным приложением.

    Контекстный менеджер обязателен: без него не выполняется lifespan,
    и приложение остаётся без фабрики сессий — проверка «API требует ключ»
    упала бы пятисоткой вместо 401.
    """
    with TestClient(create_app()) as test_client:
        yield test_client


class TestPageOpens:
    def test_returns_html(self, client: TestClient) -> None:
        response = client.get("/")
        assert response.status_code == 200
        assert response.headers["content-type"].startswith("text/html")

    @pytest.mark.parametrize("phrase", KEY_PHRASES)
    def test_contains_key_phrases(self, client: TestClient, phrase: str) -> None:
        assert phrase in client.get("/").text

    def test_no_unsubstituted_placeholders(self, client: TestClient) -> None:
        """Незаполненный плейсхолдер виден пользователю как {{ bot_url }}."""
        body = client.get("/").text
        for placeholder in PLACEHOLDERS:
            assert placeholder not in body

    def test_explains_non_custodial_tradeoff(self, client: TestClient) -> None:
        """Про невозможность возврата честнее сказать на лендинге, чем молчать."""
        body = client.get("/").text
        assert "возврат платежа" in body.lower()

    def test_mentions_reorg_event(self, client: TestClient) -> None:
        assert "payment.reverted" in client.get("/").text

    def test_does_not_overpromise_unfinished_networks(self, client: TestClient) -> None:
        """TON и Solana помечены как «в разработке», а не как готовые."""
        body = client.get("/").text
        assert "в разработке" in body
        assert "идёт проверка" in body


class TestStatic:
    def test_stylesheet_is_served(self, client: TestClient) -> None:
        response = client.get("/static/style.css")
        assert response.status_code == 200
        assert "text/css" in response.headers["content-type"]

    def test_index_is_reachable_as_file(self, client: TestClient) -> None:
        assert client.get("/static/index.html").status_code == 200

    def test_missing_asset_returns_404(self, client: TestClient) -> None:
        assert client.get("/static/нет-такого.css").status_code == 404

    def test_static_dir_points_into_package(self) -> None:
        assert static_dir().is_dir()
        assert (static_dir() / "index.html").is_file()


class TestBotLink:
    def test_link_hidden_without_username(self, client: TestClient) -> None:
        """Выдумывать ссылку на несуществующего бота нельзя."""
        body = client.get("/").text
        assert "https://t.me/" not in body
        assert 'href="/docs"' in body

    def test_link_shown_with_username(self, monkeypatch) -> None:
        from invora.core.config import get_settings

        settings = Settings(telegram_bot_username="InvoraBot")
        monkeypatch.setattr("invora.core.config.get_settings", lambda: settings)
        app = create_app()
        # Роут лендинга читает настройки при вызове, поэтому патча достаточно.
        with TestClient(app) as test_client:
            body = test_client.get("/").text
        assert "https://t.me/InvoraBot" in body
        assert 'rel="noopener"' in body

    def test_at_sign_is_tolerated(self, monkeypatch) -> None:
        from invora.core.config import get_settings

        settings = Settings(telegram_bot_username="@InvoraBot")
        monkeypatch.setattr("invora.core.config.get_settings", lambda: settings)
        with TestClient(create_app()) as test_client:
            body = test_client.get("/").text
        assert "https://t.me/InvoraBot" in body
        assert "t.me/@InvoraBot" not in body

    def test_username_is_escaped(self) -> None:
        """Имя бота приходит из настроек, но экранировать его всё равно нужно."""
        rendered = render_landing(
            "{{ bot_url }}", Settings(telegram_bot_username='злой"><script>')
        )
        assert "<script>" not in rendered


class TestNote:
    def test_default_note_used_when_empty(self) -> None:
        rendered = render_landing("{{ beta_note }}", Settings(landing_note=""))
        assert DEFAULT_NOTE in rendered

    def test_custom_note_is_used(self) -> None:
        rendered = render_landing(
            "{{ beta_note }}", Settings(landing_note="Тарифы с 1 января")
        )
        assert "Тарифы с 1 января" in rendered

    def test_note_is_escaped(self) -> None:
        rendered = render_landing(
            "{{ beta_note }}", Settings(landing_note="<b>жирный</b>")
        )
        assert "<b>жирный</b>" not in rendered
        assert "&lt;b&gt;" in rendered

    def test_whitespace_note_falls_back_to_default(self) -> None:
        rendered = render_landing("{{ beta_note }}", Settings(landing_note="   "))
        assert DEFAULT_NOTE in rendered


class TestApiUnaffected:
    def test_healthz_still_works(self, client: TestClient) -> None:
        assert client.get("/healthz").json() == {"status": "ok"}

    def test_docs_available(self, client: TestClient) -> None:
        assert client.get("/docs").status_code == 200

    def test_landing_excluded_from_openapi(self, client: TestClient) -> None:
        """Лендинг — не часть API, и в схеме ему делать нечего."""
        paths = client.get("/openapi.json").json()["paths"]
        assert "/" not in paths
        assert "/v1/invoices" in paths

    def test_api_requires_auth_from_root_path(self, client: TestClient) -> None:
        assert client.get("/v1/invoices").status_code == 401

    def test_missing_index_disables_landing(self, monkeypatch) -> None:
        """Без файлов приложение должно подниматься, а не падать.

        Путь заведомо несуществующий: создавать каталог не нужно, достаточно
        проверить реакцию на его отсутствие.
        """
        monkeypatch.setattr(
            "invora.api.landing.static_dir",
            lambda: Path("нет-такого-каталога-со-статикой"),
        )
        from invora.api.landing import register_landing

        assert register_landing(FastAPI()) is False
