"""Недоступная база в боте: человек получает ответ, а не тишину.

23.10.2026 управляемая база Amvera перестала отвечать. Бот при этом был жив,
но на любое действие не отвечал: middleware не мог открыть сессию, обработчик
не запускался, aiogram писал трассу — а в чате было пусто. Снаружи это
неотличимо от «бот умер», и владелец пошёл разбираться с ботом, хотя чинить
надо было базу.

Теперь ошибка связи ловится в middleware и превращается в короткий ответ,
который не требует базы. Настоящие ошибки кода по-прежнему пробрасываются:
их должен видеть журнал со стеком.
"""

from __future__ import annotations

import pytest

from invora.bot.middlewares import DbSessionMiddleware
from tests.bot_fakes import FakeCallbackQuery, FakeMessage


class BrokenFactory:
    """Фабрика сессий, которая не может подключиться — как при аварии базы."""

    def __call__(self):  # noqa: ANN204 — подменяет async_sessionmaker
        raise ConnectionResetError()


async def _noop_handler(event, data):  # noqa: ANN001, ANN202
    raise AssertionError("обработчик не должен запускаться без базы")


class TestOutage:
    async def test_message_gets_explanation(self) -> None:
        message = FakeMessage(text="/start")

        await DbSessionMiddleware(BrokenFactory())(_noop_handler, message, {})

        assert message.last_sent.text.startswith("🛠")
        assert "база" in message.last_sent.text

    async def test_press_gets_a_toast(self) -> None:
        """Нажатие отвечает всплывающим текстом: экран не перерисовать без базы."""

        callback = FakeCallbackQuery(data="menu:tariff", message=FakeMessage())

        await DbSessionMiddleware(BrokenFactory())(_noop_handler, callback, {})

        text, alert = callback.last_answer
        assert alert is True
        assert text is not None and "база" in text

    async def test_other_errors_are_not_swallowed(self) -> None:
        """Ошибка кода — не авария базы: её должен разбирать журнал."""

        class RaisingFactory:
            def __call__(self):  # noqa: ANN204
                raise ValueError("не наша авария")

        message = FakeMessage(text="/start")

        with pytest.raises(ValueError):
            await DbSessionMiddleware(RaisingFactory())(_noop_handler, message, {})

        assert message.sent == [], "на ошибку кода отправлен ответ про аварию"
