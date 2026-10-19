"""Уведомления владельцу о заявках: приход, отправка и утренняя сводка.

ЗАЧЕМ. Владелец сформулировал боль буквально: «я каждые полчаса захожу
в бот, посмотреть, не появились ли новые заявки». Опрос — не его работа.
Проверяется три уровня:

  * пришёл новый человек — сообщение сразу, но только один раз;
  * прислал заявку — отдельное сообщение (проверяется в
    `test_bot_application.py`, здесь только связь через общий рассыльщик);
  * раз в сутки — сводка: сколько ждёт с заполненной заявкой и сколько
    открыли бота и не заполнили.

Сводка идёт через `services.alerts.message_owners`: язык у каждого получателя
свой, ошибка одного не мешает другому.
"""

from __future__ import annotations

from datetime import timedelta
from types import SimpleNamespace

from aiogram.types import InputRichMessage

from invora.bot import admin_texts, rich
from invora.bot.middlewares import MerchantMiddleware
from invora.bot.pending_digest import send_pending_digest
from invora.core.config import Settings
from invora.db.models import Merchant, MerchantStatus, utcnow
from invora.services import admin as service
from tests.bot_fakes import FakeBot, FakeCallbackQuery, FakeMessage, FakeState, callback_data_of

ADMIN_ID = 777
NEWCOMER_ID = 901

SETTINGS = Settings(secret_key="", admin_telegram_ids=[ADMIN_ID])


async def seed_owner(session_factory, *, language: str | None = None) -> None:
    async with session_factory() as session:
        session.add(Merchant(telegram_id=ADMIN_ID, title="Владелец", language=language))
        await session.commit()


async def seed_pending(
    session_factory,
    *,
    telegram_id: int,
    age: timedelta,
    submitted: bool,
) -> None:
    async with session_factory() as session:
        moment = utcnow() - age
        session.add(
            Merchant(
                telegram_id=telegram_id,
                title="Бот «Ромашка»",
                status=MerchantStatus.PENDING,
                created_at=moment,
                application_at=moment if submitted else None,
                application_what="доступ к каналу" if submitted else None,
                application_link="@signal_bot" if submitted else None,
                application_flow="оплата → ссылка на месяц" if submitted else None,
            )
        )
        await session.commit()


class TestNewcomerNotice:
    """«Кто-то пришёл» — одно сообщение, и только при создании записи."""

    async def _run(self, session, message, bot: FakeBot, user_id: int = NEWCOMER_ID):
        called: dict = {}

        async def handler(event, data):  # noqa: ANN001, ANN202, ARG001
            called["ran"] = True
            return "ok"

        await MerchantMiddleware()(
            handler,
            message,
            {
                "session": session,
                "settings": SETTINGS,
                "event_from_user": SimpleNamespace(id=user_id, full_name="Новый"),
                "bot": bot,
                "state": FakeState(),
            },
        )
        return called

    async def test_owner_learns_about_the_first_visit(self, session) -> None:
        bot = FakeBot()
        message = FakeMessage(user_id=NEWCOMER_ID, text="/start")

        await self._run(session, message, bot)

        to_owner = [item for item in bot.rich if item[0] == ADMIN_ID]
        assert to_owner, "владелец не узнал, что кто-то пришёл"
        assert "Новый мерчант" in rich.plain_text(to_owner[-1][1])
        assert "admin:pending:0" in callback_data_of(to_owner[-1][2])

    async def test_the_second_visit_is_silent(self, session) -> None:
        bot = FakeBot()
        await self._run(session, FakeMessage(user_id=NEWCOMER_ID, text="/start"), bot)
        first = len([item for item in bot.rich if item[0] == ADMIN_ID])

        await self._run(session, FakeMessage(user_id=NEWCOMER_ID, text="/start"), bot)

        second = len([item for item in bot.rich if item[0] == ADMIN_ID])
        assert first == 1 and second == 1, "уведомление пришло повторно"

    async def test_the_newcomer_still_gets_the_gate(self, session) -> None:
        """Уведомление владельцу не заменяет экран человеку."""
        bot = FakeBot()
        message = FakeMessage(user_id=NEWCOMER_ID, text="/start")

        await self._run(session, message, bot)

        assert "Заявка на проверке" in message.last_sent.text
        assert "app:start" in callback_data_of(message.last_sent.markup)


class TestDigestNumbers:
    """Сводка: заполненные заявки и начатые подключения считаются раздельно."""

    async def test_submitted_and_started_are_counted_apart(
        self, session_factory
    ) -> None:
        await seed_pending(
            session_factory, telegram_id=1, age=timedelta(hours=5), submitted=True
        )
        await seed_pending(
            session_factory, telegram_id=2, age=timedelta(hours=9), submitted=False
        )
        async with session_factory() as session:
            session.add(Merchant(telegram_id=3, status=MerchantStatus.ACTIVE))
            await session.commit()

        async with session_factory() as session:
            digest = await service.pending_digest(session)

        assert digest.submitted == 1
        assert digest.started == 1
        assert digest.total == 2

    async def test_oldest_submitted_request_is_reported(self, session_factory) -> None:
        await seed_pending(
            session_factory, telegram_id=1, age=timedelta(hours=20), submitted=True
        )
        await seed_pending(
            session_factory, telegram_id=2, age=timedelta(hours=2), submitted=True
        )

        async with session_factory() as session:
            digest = await service.pending_digest(session)

        assert digest.oldest is not None
        assert digest.oldest < utcnow() - timedelta(hours=19)

    async def test_empty_queue_is_silent(self, session_factory) -> None:
        """«Заявок нет» каждый день — шум, который перестают читать."""
        bot = FakeBot()

        sent = await send_pending_digest(session_factory, bot, owner_ids=[ADMIN_ID])

        assert sent == 0
        assert bot.sent == [] and bot.rich == []


class TestDigestDelivery:
    """Сводка доходит до владельца — с кнопкой и на его языке."""

    async def test_digest_comes_with_the_queue_button(self, session_factory) -> None:
        await seed_owner(session_factory)
        await seed_pending(
            session_factory, telegram_id=1, age=timedelta(hours=7), submitted=True
        )
        bot = FakeBot()

        sent = await send_pending_digest(session_factory, bot, owner_ids=[ADMIN_ID])

        assert sent == 1
        chat_id, content, markup = bot.rich[-1]
        assert chat_id == ADMIN_ID
        assert "ждут решения" in rich.plain_text(content)
        assert "admin:pending:0" in callback_data_of(markup)

    async def test_digest_is_a_rich_message(self, session_factory) -> None:
        """Сводка приходит rich-сообщением: у неё заголовок отдельным блоком."""
        await seed_owner(session_factory)
        await seed_pending(
            session_factory, telegram_id=1, age=timedelta(hours=7), submitted=True
        )
        bot = FakeBot()

        await send_pending_digest(session_factory, bot, owner_ids=[ADMIN_ID])

        content = bot.rich[-1][1]
        assert isinstance(content, InputRichMessage)
        assert content.blocks[0].type.value == "heading"

    async def test_digest_is_in_the_owner_language(self, session_factory) -> None:
        await seed_owner(session_factory, language="en")
        await seed_pending(
            session_factory, telegram_id=1, age=timedelta(hours=7), submitted=True
        )
        bot = FakeBot()

        await send_pending_digest(session_factory, bot, owner_ids=[ADMIN_ID])

        assert "waiting for a decision" in rich.plain_text(bot.rich[-1][1])

    async def test_started_but_not_filled_is_named(self, session_factory) -> None:
        """Человека, который открыл бота и ушёл, видно отдельной строкой."""
        await seed_owner(session_factory)
        await seed_pending(
            session_factory, telegram_id=1, age=timedelta(hours=3), submitted=False
        )
        bot = FakeBot()

        await send_pending_digest(session_factory, bot, owner_ids=[ADMIN_ID])

        text = rich.plain_text(bot.rich[-1][1])
        assert "не заполнили" in text
        assert "С заполненной заявкой: 0" in text


class TestDigestText:
    def test_text_names_both_numbers(self) -> None:
        digest = service.PendingDigest(submitted=2, started=1, oldest=utcnow())

        text = rich.plain_text(admin_texts.pending_digest(digest))

        assert "С заполненной заявкой: 2" in text
        assert "не заполнили: 1" in text
        assert "Самая старая" in text
