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


class TestLanguageMiddleware:
    """Язык выбирается по языку клиента и не достаётся следующему апдейту."""

    @staticmethod
    def _data(code: str | None) -> dict:
        from types import SimpleNamespace

        return {"event_from_user": SimpleNamespace(id=1, language_code=code)}

    async def test_russian_client_gets_russian(self) -> None:
        from invora import i18n as locales
        from invora.bot.middlewares import LanguageMiddleware

        seen: list[str] = []

        async def handler(event, data):  # noqa: ANN001, ANN202, ARG001
            seen.append(locales.current_language())
            return "ok"

        await LanguageMiddleware()(handler, object(), self._data("ru"))

        assert seen == ["ru"]

    async def test_any_other_client_gets_english(self) -> None:
        from invora import i18n as locales
        from invora.bot.middlewares import LanguageMiddleware

        seen: list[str] = []

        async def handler(event, data):  # noqa: ANN001, ANN202, ARG001
            seen.append(locales.t("btn.stats"))
            return "ok"

        await LanguageMiddleware()(handler, object(), self._data("de-DE"))

        assert seen == ["📊 Statistics"], "английский интерфейс не включился"

    async def test_language_does_not_leak_to_the_next_update(self) -> None:
        """Апдейты идут последовательно: незакрытый язык достался бы другому."""
        from invora import i18n as locales
        from invora.bot.middlewares import LanguageMiddleware

        async def english(event, data):  # noqa: ANN001, ANN202, ARG001
            return locales.current_language()

        await LanguageMiddleware()(english, object(), self._data("en"))

        assert locales.current_language() == "ru"
        assert locales.t("btn.stats") == "📊 Статистика"

    async def test_unknown_code_gets_english(self) -> None:
        from invora import i18n as locales
        from invora.bot.middlewares import LanguageMiddleware

        async def handler(event, data):  # noqa: ANN001, ANN202, ARG001
            return locales.current_language()

        assert await LanguageMiddleware()(handler, object(), self._data(None)) == "en"


class TestLanguageIsRemembered:
    """Язык запоминается в базе: воркеры шлют уведомления без апдейта."""

    async def test_language_is_stored_on_the_merchant(self, session) -> None:
        from types import SimpleNamespace

        from invora import i18n as locales
        from invora.bot.middlewares import LanguageMiddleware, MerchantMiddleware
        from invora.services.merchants import get_or_create_merchant

        merchant, _ = await get_or_create_merchant(session, 555_001, title="Тест")
        await session.flush()
        assert merchant.language is None, "язык не должен появляться сам"

        async def handler(event, data):  # noqa: ANN001, ANN202, ARG001
            return "ok"

        data = {
            "session": session,
            "settings": SimpleNamespace(admin_telegram_ids=[]),
            "event_from_user": SimpleNamespace(
                id=555_001, full_name="Тест", language_code="en-US"
            ),
        }
        # Порядок как в диспетчере: язык ставится до определения мерчанта.
        token = locales.set_language("en")
        try:
            await MerchantMiddleware()(handler, SimpleNamespace(), data)
        finally:
            locales.reset_language(token)

        assert merchant.language == "en", "язык не запомнился"

    async def test_language_middleware_is_registered_before_the_merchant(
        self, session_factory
    ) -> None:
        """Порядок middleware — не деталь: от него зависит текст отказа."""
        from aiogram import Router

        from invora.bot.app import build_dispatcher
        from invora.bot.middlewares import LanguageMiddleware, MerchantMiddleware
        from invora.core.config import Settings
        from invora.core.security import SecretBox

        settings = Settings(
            secret_key=SecretBox.generate_key(), telegram_bot_token="1:abc"
        )
        # Свой пустой роутер: общий собирается один раз на процесс, и вторая
        # сборка заняла бы уже подключённые модульные роутеры (это ломало
        # проверку соответствия кнопок обработчикам — она строит тот же роутер).
        dispatcher = build_dispatcher(
            settings,
            session_factory,
            SecretBox(settings.secret_key),
            router=Router(name="проверка языка"),
        )
        order = [type(item).__name__ for item in dispatcher.update.outer_middleware]

        assert order.index(LanguageMiddleware.__name__) < order.index(
            MerchantMiddleware.__name__
        ), "язык должен выбираться до текста отказа мерчанту"
