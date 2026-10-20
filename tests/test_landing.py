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
    "не держим ваши средства",
    "Деньги идут сразу",
    "Комиссии с оборота нет",
    "Как это выглядит для вашего клиента",
    "Чего мы не делаем",
    "Вопросы, которые задают первыми",
)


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

    def test_admits_what_we_do_not_do(self, client: TestClient) -> None:
        """Честный блок экономит время и нам, и клиенту.

        Технический покупатель устал от «всё поддерживается». Прямо сказанное
        «мы этого не делаем» читается как признак того, что и остальному можно
        верить.
        """
        body = client.get("/").text
        assert "Не принимаем звёзды Telegram за вас" in body
        assert "Не проводим фиат" in body
        assert "Не делаем возвратов" in body

    def test_does_not_overpromise_unfinished_networks(self, client: TestClient) -> None:
        """Непроверенные сети помечены честно, а не как готовые.

        Tron проверен живыми платежами, остальные — только чтением цепи.
        Разница названа прямо: обещать «поддерживается» там, где платежей
        не проводили, значит обещать чужую работу.
        """
        body = client.get("/").text
        assert "проверена живыми платежами" in body
        assert "живых платежей не проводили" in body
        assert "не проводим" in body


class TestContentComesFromCode:
    """Цены и состояния сетей обязаны приходить из кода, а не из вёрстки.

    Вписанное руками число на витрине расходится с реальностью молча,
    и человек узнаёт об этом уже при оплате.
    """

    def test_package_prices_come_from_the_catalog(self, monkeypatch) -> None:
        from decimal import Decimal

        from invora.core import tariffs

        monkeypatch.setattr(
            tariffs,
            "packages",
            lambda price=None: (
                tariffs.Package(
                    id="probe", title="Проверка", invoices=7, price_minor=1_234_000
                ),
            ),
        )
        rendered = render_landing("{{ packages }}", Settings())

        assert "Проверка" in rendered
        assert "1.234 USDT" in rendered
        assert "7 счетов" in rendered

    def test_free_quota_and_price_come_from_config(self) -> None:
        from decimal import Decimal

        from invora.core.tariffs import FREE_INVOICES_PER_MONTH, format_price
        from invora.core.tariffs import price_per_invoice_minor

        rendered = render_landing(
            "{{ free_invoices }}|{{ price_per_invoice }}",
            Settings(price_per_invoice=Decimal("0.02")),
        )

        assert rendered == (
            f"{FREE_INVOICES_PER_MONTH}|"
            f"{format_price(price_per_invoice_minor(Decimal('0.02')))}"
        )

    def test_configured_price_reaches_the_page_and_the_packages(self) -> None:
        """Цена задаётся настройкой — витрина обязана показать именно её.

        Здесь ловится расхождение, которое дороже всего: в настройке одна
        цена, а в карточках пакетов другая. Витрина и биллинг должны читать
        одно число, поэтому проверяются обе страницы сразу.
        """
        from decimal import Decimal

        settings = Settings(price_per_invoice=Decimal("0.03"))

        page = render_landing("{{ price_per_invoice }}|{{ packages }}", settings)

        assert "0.03" in page
        assert "7.5 USDT" in page, "пакеты не поехали за ценой"
        assert "0.015 USDT" in page

    def test_manual_package_table_comes_from_the_catalog(self) -> None:
        """Таблица пакетов в учебнике не должна быть переписана руками."""
        from decimal import Decimal

        from invora.api.landing import render_package_rows

        rows = render_package_rows(Decimal("0.02"))

        assert "5 USDT" in rows
        assert "450 ⭐" in rows
        assert "0.0075 USDT" in rows

    def test_all_networks_are_enabled(self) -> None:
        """Все четыре сети включены — это продукт, а не настройка деплоя.

        Раньше состояние бралось из настроек экземпляра: в сборке без RPC
        строка становилась «выключенной», и владелец прочитал это как «сеть
        не работает». Правду о настройках показывает пульт, а витрина говорит
        о продукте: сеть включена, а вот проверена ли она живыми платежами —
        написано в подписи, и это остаётся честным.
        """
        rendered = render_landing("{{ networks }}", Settings(bsc_rpc_urls=[]))

        assert rendered.count("включена") == 4
        assert "выключена" not in rendered
        for network in ("Tron", "BSC", "TON", "Solana"):
            assert network in rendered
        assert "проверена живыми платежами" in rendered
        assert "живых платежей не проводили" in rendered

    def test_no_external_resources(self, client: TestClient) -> None:
        """Внешних ресурсов почти нет: только шрифты и ссылка на бота.

        Шрифты разрешены решением владельца: типографика — часть дизайна,
        а без графического шрифта страница выглядит иначе на каждом
        устройстве. Всё остальное (скрипты, картинки, аналитика) по-прежнему
        запрещено: страница должна открываться быстро и не рассказывать
        третьим сторонам, кто её смотрит.
        """
        import re

        body = client.get("/").text
        external = re.findall(r'(?:src|href)="(https?://[^"]+)"', body)
        allowed = ("t.me/", "fonts.googleapis.com", "fonts.gstatic.com")
        assert all(any(marker in link for marker in allowed) for link in external), external
        assert "<script" not in body.lower()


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
    def test_link_shown_by_default(self, client: TestClient) -> None:
        """По умолчанию ведём на НАШ бот: он один на весь сервис.

        В отличие от ботов мерчантов, его имя известно заранее, поэтому
        значение по умолчанию осмысленное, а не выдуманное.
        """
        body = client.get("/").text
        assert "https://t.me/IamInvora_bot" in body

    def test_link_hidden_without_username(self, monkeypatch) -> None:
        """Если имя неизвестно — выдумывать ссылку нельзя, ведём к документации."""
        from invora.core.config import get_settings

        settings = Settings(telegram_bot_username="")
        monkeypatch.setattr("invora.core.config.get_settings", lambda: settings)
        with TestClient(create_app()) as test_client:
            body = test_client.get("/").text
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


class TestMarkupIsSound:
    """Проверки вёрстки без браузера.

    Браузера на машине сборки нет, и запускать его ради одной страницы
    незачем. Но два класса ошибок ловятся и так, и оба заметны только
    глазами в браузере: незакрытый тег ломает всю страницу, а опечатка
    в имени класса оставляет блок без оформления — и то и другое
    на глаз в исходнике не видно.
    """

    def test_all_tags_are_closed(self, client: TestClient) -> None:
        from html.parser import HTMLParser

        void = {
            "area", "base", "br", "col", "embed", "hr", "img", "input",
            "link", "meta", "param", "source", "track", "wbr",
        }

        class Checker(HTMLParser):
            def __init__(self) -> None:
                super().__init__()
                self.stack: list[str] = []
                self.problems: list[str] = []

            def handle_starttag(self, tag, attrs):  # noqa: ANN001
                if tag not in void:
                    self.stack.append(tag)

            def handle_endtag(self, tag):  # noqa: ANN001
                if tag in void:
                    return
                if not self.stack:
                    self.problems.append(f"закрыт тег {tag} без открытия")
                    return
                opened = self.stack.pop()
                if opened != tag:
                    self.problems.append(f"ожидался </{opened}>, а закрыт </{tag}>")

        checker = Checker()
        checker.feed(client.get("/").text)
        assert checker.problems == [], checker.problems
        assert checker.stack == [], f"не закрыты теги: {checker.stack}"

    def test_every_class_used_in_html_is_styled(self, client: TestClient) -> None:
        """Опечатка в имени класса оставляет блок без оформления."""
        import re

        body = client.get("/").text
        css = (static_dir() / "style.css").read_text(encoding="utf-8")
        used = {
            name
            for attr in re.findall(r'class="([^"]+)"', body)
            for name in attr.split()
        }
        styled = set(re.findall(r"\.([A-Za-z][\w-]*)", css))
        missing = sorted(used - styled)
        assert missing == [], f"классы без стилей: {missing}"

    def test_css_braces_are_balanced(self) -> None:
        css = (static_dir() / "style.css").read_text(encoding="utf-8")
        assert css.count("{") == css.count("}"), "несбалансированные скобки в CSS"

    def test_css_has_no_external_imports(self) -> None:
        css = (static_dir() / "style.css").read_text(encoding="utf-8")
        assert "@import" not in css
        assert "url(http" not in css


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
