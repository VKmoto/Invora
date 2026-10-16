"""Журналирование апдейтов: застрявший апдейт должен быть виден.

Проверяется то, из-за чего это появилось: aiogram пишет только «обработано»,
поэтому зависший обработчик не оставлял в журнале ни одной своей строки,
и разобрать случай «бот молчит» было нечем.
"""

from __future__ import annotations

import logging

import pytest

from invora.bot.middlewares import UpdateLogMiddleware, describe_update
from tests.bot_fakes import FakeCallbackQuery, FakeMessage


class TestDescribeUpdate:
    def test_callback_shows_the_button(self) -> None:
        """Кнопка — единственное, по чему потом можно найти сценарий."""
        callback = FakeCallbackQuery(data="tariff:pay:crypto:start")

        assert describe_update(callback) == "кнопка tariff:pay:crypto:start"

    def test_command_shows_only_its_name(self) -> None:
        """Аргумент команды может содержать данные — в журнал он не идёт."""
        message = FakeMessage(text="/start 12345")

        assert describe_update(message) == "команда /start"

    def test_message_text_is_not_written(self) -> None:
        """В тексте бывают адреса кошельков: журнал не место для них."""
        message = FakeMessage(text="TXk9ABCdefGHIJKlmnoPQRstuVWXyz12345")

        described = describe_update(message)

        assert "TXk9" not in described
        assert "не пишется" in described


class TestUpdateLogMiddleware:
    async def test_start_of_update_is_written(self, caplog: pytest.LogCaptureFixture) -> None:
        middleware = UpdateLogMiddleware()
        seen: list[str] = []

        async def handler(event, data):  # noqa: ANN001, ANN202, ARG001
            seen.append("вызван")
            return "готово"

        with caplog.at_level(logging.INFO, logger="invora.bot.middlewares"):
            result = await middleware(handler, FakeCallbackQuery(data="menu:main"), {})

        assert result == "готово"
        assert seen == ["вызван"], "handler не должен подменяться"
        assert "апдейт начат: кнопка menu:main" in caplog.text
