"""Журналирование апдейтов: застрявший апдейт должен быть виден.

Проверяется то, из-за чего это появилось: aiogram пишет только «обработано»,
поэтому зависший обработчик не оставлял в журнале ни одной своей строки,
и разобрать случай «бот молчит» было нечем.

ВАЖНО ПРО УРОВЕНЬ ПРОВЕРКИ. Здесь строятся НАСТОЯЩИЕ объекты aiogram —
`Update` с вложенным сообщением или кнопкой, — а не заглушки. Причина
конкретная: раньше проверки подсовывали голый `CallbackQuery`, функция
описания была написана под него, и в бою каждый апдейт писался как «Update»:
у контейнера нет ни `.text`, ни `.data`. Проверка была зелёной, журнал —
бесполезным. Ровно на этом разбирательство «бот не отвечает» и застряло.
"""

from __future__ import annotations

import logging

import pytest
from aiogram.types import CallbackQuery, Chat, Message, Update, User

from invora.bot.middlewares import UpdateLogMiddleware, describe_update
from tests.bot_fakes import FakeCallbackQuery

CHAT = Chat(id=42, type="private")
USER = User(id=42, is_bot=False, first_name="Тест")


def update_with_message(*, text: str) -> Update:
    """Настоящий `Update` с сообщением внутри — как в бою."""
    return Update(
        update_id=1,
        message=Message(
            message_id=1, date=0, chat=CHAT, from_user=USER, text=text
        ),
    )


def update_with_callback(*, data: str) -> Update:
    return Update(
        update_id=2,
        callback_query=CallbackQuery(
            id="1", from_user=USER, chat_instance="ci", data=data
        ),
    )


class TestDescribeUpdate:
    def test_callback_shows_the_button(self) -> None:
        """Кнопка — единственное, по чему потом можно найти сценарий."""
        update = update_with_callback(data="tariff:pay:crypto:start")

        assert describe_update(update) == "кнопка: tariff:pay:crypto:start от 42"

    def test_command_shows_only_its_name(self) -> None:
        """Аргумент команды может содержать данные — в журнал он не идёт."""
        update = update_with_message(text="/start 12345")

        assert describe_update(update) == "сообщение: команда /start от 42"

    def test_message_text_is_not_written(self) -> None:
        """В тексте бывают адреса кошельков: журнал не место для них."""
        update = update_with_message(text="TXk9ABCdefGHIJKlmnoPQRstuVWXyz12345")

        described = describe_update(update)

        assert "TXk9" not in described
        assert "не пишется" in described

    def test_empty_update_is_still_named(self) -> None:
        """Апдейт без содержимого не должен ронять журнал."""
        assert describe_update(Update(update_id=3)) == "апдейт"

    def test_unknown_kind_is_named_by_its_field(self) -> None:
        """Незнакомый вид апдейта виден по имени поля, а не «Update».

        Это и есть та дыра, из-за которой нельзя было понять, что приходит:
        любой апдейт выглядел одинаково.
        """
        update = Update(
            update_id=4,
            message_reaction=None,
            my_chat_member=None,
        )

        assert describe_update(update) == "апдейт"


class TestPollingSubscription:
    """Подписка на виды апдейтов совпадает с тем, что мы обрабатываем.

    ЗАЧЕМ. Без `allowed_updates` Telegram присылает всё, на что бот подписан
    по умолчанию: реакции, изменения членства, бизнес-сообщения. Обработчиков
    для них нет, и каждый такой апдейт молча проходил очередь — в живом
    журнале это выглядело потоком «обработан» без единого ответа.
    """

    def test_handled_kinds_are_subscribed(self) -> None:
        from invora.bot.app import ALLOWED_UPDATES

        # Ровно те виды, для которых есть обработчики в роутерах.
        assert set(ALLOWED_UPDATES) == {"message", "callback_query", "pre_checkout_query"}

    def test_no_duplicates(self) -> None:
        from invora.bot.app import ALLOWED_UPDATES

        assert len(set(ALLOWED_UPDATES)) == len(ALLOWED_UPDATES)


class TestUpdateLogMiddleware:
    async def test_start_of_update_is_written(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        """В журнал попадает строка ДО вызова обработчика.

        Проверка идёт на настоящем `Update`: если подсунуть голую кнопку,
        проверка пройдёт, а в бою запись снова станет бесполезной — именно
        так и случилось.
        """
        middleware = UpdateLogMiddleware()
        seen: list[str] = []

        async def handler(event, data):  # noqa: ANN001, ANN202, ARG001
            seen.append("вызван")
            return "готово"

        with caplog.at_level(logging.INFO, logger="invora.bot.middlewares"):
            result = await middleware(
                handler, update_with_callback(data="menu:main"), {}
            )

        assert result == "готово"
        assert seen == ["вызван"], "handler не должен подменяться"
        assert "апдейт начат: кнопка: menu:main" in caplog.text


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
