"""Поддержка: обращение уходит владельцу, ответ возвращается мерчанту.

Проверяется ровно то, что было обещано на главной странице и чего не было
в боте: мерчант пишет — владелец получает, владелец отвечает — мерчант
получает ответ. Плюс два отказа, которые легко сделать молчаливыми:
нет получателя обращений и ответ не на обращение.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from invora.bot.handlers import support
from invora.core.config import Settings
from invora.db.models import Merchant, Plan


class FakeBot:
    def __init__(self) -> None:
        self.sent: list[tuple[int, str]] = []

    async def send_message(self, chat_id: int, text: str):  # noqa: ANN201
        self.sent.append((chat_id, text))
        return SimpleNamespace(message_id=1000 + len(self.sent))


class FakeChat:
    def __init__(self, chat_id: int) -> None:
        self.id = chat_id


class FakeMessage:
    def __init__(self, *, bot: FakeBot, chat_id: int = 500, text: str = "") -> None:
        self.bot = bot
        self.chat = FakeChat(chat_id)
        self.text = text
        self.message_id = 7
        self.reply_to_message = None
        self.answers: list[str] = []

    async def delete(self) -> None:
        return None

    async def answer(self, text: str, reply_markup=None):  # noqa: ANN001, ANN201, ARG002
        self.answers.append(text)
        sent = FakeMessage(bot=self.bot, chat_id=self.chat.id, text=text)
        return sent


class FakeState:
    def __init__(self) -> None:
        self.state = None
        self.data: dict = {}

    async def set_state(self, state):  # noqa: ANN001
        self.state = state

    async def get_data(self) -> dict:
        return self.data

    async def update_data(self, **kwargs) -> None:  # noqa: ANN003
        self.data.update(kwargs)

    async def clear(self) -> None:
        self.state = None


def merchant(*, telegram_id: int = 500, title: str = "Магазин") -> Merchant:
    """Мерчант, от чьего имени пришло сообщение.

    В проверках ответа это ДОЛЖЕН быть владелец: обработчик проверяет, что
    ответил именно он, и посторонний не может писать мерчанту от имени сервиса.
    """
    return Merchant(id=3, telegram_id=telegram_id, title=title, plan=Plan.FREE)


def settings_with(*ids: int) -> Settings:
    return Settings(secret_key="", admin_telegram_ids=list(ids))


@pytest.fixture(autouse=True)
def _clean_tracking() -> None:
    support.reset_support_tracking()


class TestMerchantToOwner:
    async def test_request_reaches_the_owner(self) -> None:
        bot = FakeBot()
        message = FakeMessage(bot=bot, chat_id=500, text="Не находит платёж")
        state = FakeState()

        await support.receive_support(
            message, merchant(), state, settings_with(900)
        )

        assert len(bot.sent) == 1
        chat_id, text = bot.sent[0]
        assert chat_id == 900, "обращение ушло не владельцу"
        assert "Не находит платёж" in text
        assert "Магазин" in text and "500" in text, "владелец не узнает, кто пишет"
        assert state.state is None, "состояние не сброшено"

    async def test_merchant_is_told_the_request_was_sent(self) -> None:
        bot = FakeBot()
        message = FakeMessage(bot=bot, chat_id=500, text="Вопрос")

        await support.receive_support(message, merchant(), FakeState(), settings_with(900))

        assert any("отправлено" in text.lower() for text in message.answers)

    async def test_without_owner_the_merchant_is_told_the_truth(self) -> None:
        """Молчание после «отправил» хуже отказа: ответа не будет вовсе."""
        bot = FakeBot()
        message = FakeMessage(bot=bot, chat_id=500, text="Вопрос")

        await support.receive_support(message, merchant(), FakeState(), settings_with())

        assert bot.sent == [], "нечего было отправлять"
        assert any("недоступна" in text.lower() for text in message.answers)


class TestOwnerToMerchant:
    async def test_reply_reaches_the_merchant(self) -> None:
        bot = FakeBot()
        # Обращение уже доставлено владельцу, ответ приходит на сообщение 42.
        support.remember_owner_message(
            admin_chat_id=900, message_id=42, merchant_chat_id=500
        )
        reply = FakeMessage(bot=bot, chat_id=900, text="Проверьте сумму")
        reply.reply_to_message = SimpleNamespace(message_id=42)

        await support.owner_reply(reply, merchant(telegram_id=900), settings_with(900))

        assert bot.sent and bot.sent[0][0] == 500, "ответ не дошёл мерчанту"
        assert "Проверьте сумму" in bot.sent[0][1]

    async def test_reply_without_a_request_says_so(self) -> None:
        bot = FakeBot()
        reply = FakeMessage(bot=bot, chat_id=900, text="Ответ в пустоту")
        reply.reply_to_message = SimpleNamespace(message_id=999)

        await support.owner_reply(reply, merchant(telegram_id=900), settings_with(900))

        assert bot.sent == []
        assert any("не понял" in text.lower() for text in reply.answers)

    async def test_stranger_cannot_answer_on_behalf_of_support(self) -> None:
        """Не владелец — не отвечает: иначе ответ шёл бы от имени сервиса.

        Отправитель здесь обычный мерчант (его id нет в списке владельцев),
        и бот обязан промолчать, даже если сообщение выглядит как ответ
        на обращение.
        """
        bot = FakeBot()
        support.remember_owner_message(
            admin_chat_id=500, message_id=42, merchant_chat_id=777
        )
        reply = FakeMessage(bot=bot, chat_id=500, text="Я тоже хочу")
        reply.reply_to_message = SimpleNamespace(message_id=42)

        await support.owner_reply(reply, merchant(), settings_with(900))

        assert bot.sent == [], "ответ постороннего ушёл мерчанту"
