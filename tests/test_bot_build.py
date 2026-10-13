"""Тесты сборки бота.

Проверяется настройка адреса Bot API: из российской сети `api.telegram.org`
недоступен без VPN, и возможность указать прокси или локальный сервер Bot API
определяет, можно ли вообще запустить бота локально.
"""

from __future__ import annotations

import pytest
from aiogram.client.session.aiohttp import AiohttpSession

from invora.bot.app import DEFAULT_API_BASE, build_bot
from invora.core.config import Settings

#: Формат токена проверяется aiogram, поэтому он должен быть правдоподобным.
#: Секретная часть — один повторяющийся символ, чтобы токен был заведомо
#: ненастоящим: его разрешает сканер секретов, и он виден глазом.
FAKE_TOKEN = "123456789:AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA"


def make_settings(**overrides) -> Settings:
    base = {"telegram_bot_token": FAKE_TOKEN, "secret_key": "x" * 44}
    base.update(overrides)
    return Settings(**base)


def api_base_of(bot) -> str:
    """Адрес Bot API без шаблона пути.

    `TelegramAPIServer.base` — это шаблон вида
    `https://api.telegram.org/bot{token}/{method}`, поэтому хвост отрезается.
    """
    return bot.session.api.base.split("/bot{token}")[0].rstrip("/")


class TestDefaultAddress:
    def test_uses_telegram_directly(self) -> None:
        bot = build_bot(make_settings())
        assert api_base_of(bot) == DEFAULT_API_BASE

    def test_token_is_passed_through(self) -> None:
        bot = build_bot(make_settings())
        assert bot.token == FAKE_TOKEN


class TestCustomAddress:
    def test_custom_base_is_used(self) -> None:
        """Так бот ходит через прокси, когда Telegram напрямую недоступен."""
        bot = build_bot(make_settings(telegram_api_base="http://localhost:8081"))
        assert api_base_of(bot) == "http://localhost:8081"

    def test_proxy_address_is_used(self) -> None:
        bot = build_bot(make_settings(telegram_api_base="https://tg-proxy.example.tech"))
        assert api_base_of(bot) == "https://tg-proxy.example.tech"

    def test_trailing_slash_is_tolerated(self) -> None:
        """Лишний слэш не должен портить путь запроса."""
        bot = build_bot(make_settings(telegram_api_base="http://localhost:8081/"))
        assert api_base_of(bot) == "http://localhost:8081"

    def test_session_is_http(self) -> None:
        bot = build_bot(make_settings(telegram_api_base="http://localhost:8081"))
        assert isinstance(bot.session, AiohttpSession)

    def test_custom_base_keeps_bot_usable(self) -> None:
        """Смена адреса не должна ломать сам объект бота."""
        bot = build_bot(make_settings(telegram_api_base="http://localhost:8081"))
        assert bot.token == FAKE_TOKEN
        assert bot.default.parse_mode == "HTML"


class TestRolesAgree:
    def test_worker_and_bot_use_one_setting(self) -> None:
        """Адрес Bot API задаётся одной переменной на все роли.

        Иначе бот ходил бы через прокси, а уведомления мерчанту — напрямую,
        и половина сервиса молча не работала бы. Проверяется фактический
        адрес отправки, а не поле объекта.
        """
        from invora.workers.notifier import TelegramNotifier

        settings = make_settings(telegram_api_base="https://tg-proxy.example.tech")
        notifier = TelegramNotifier(
            # Для проверки адреса база не нужна: запрос не отправляется.
            session_factory=None,  # type: ignore[arg-type]
            token=FAKE_TOKEN,
            api_base=settings.telegram_api_base,
        )

        assert notifier._url() == (  # noqa: SLF001
            f"https://tg-proxy.example.tech/bot{FAKE_TOKEN}/sendMessage"
        )
        assert api_base_of(build_bot(settings)) == settings.telegram_api_base


@pytest.mark.parametrize("base", ["", "   "])
def test_empty_base_falls_back_to_default(base: str) -> None:
    """Пустое значение — это «не задано», а не «ходить в никуда»."""
    bot = build_bot(make_settings(telegram_api_base=base))
    assert api_base_of(bot) == DEFAULT_API_BASE
