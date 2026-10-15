"""Экран в переписке должен быть ОДИН.

ЗАЧЕМ ОТДЕЛЬНЫЙ НАБОР. Панель копилась стопкой, и ни одна проверка этого
не ловила: каждая по отдельности работала верно, а вместе они давали
в переписке несколько панелей. Случай с живого прогона: человек добавлял
кошелёк, последний шаг приходил отдельной репликой с кнопкой «В меню»,
нажатие по ней делало экраном реплику, а прежний экран оставался навсегда.

Проверяется сам инвариант: если экраном становится другое сообщение,
прошлое убирается.
"""

from __future__ import annotations

from invora.bot import ui


class StubChat:
    id = 555


class StubMessage:
    def __init__(self, bot: "StubBot", message_id: int) -> None:
        self.bot = bot
        self.chat = StubChat()
        self.message_id = message_id
        self.text: str | None = None

    async def edit_text(self, text: str, reply_markup=None) -> None:  # noqa: ANN001
        if text == self.text:
            from aiogram.exceptions import TelegramBadRequest

            raise TelegramBadRequest(method=None, message="message is not modified")  # type: ignore[arg-type]
        self.text = text
        self.bot.edited.append(self.message_id)

    async def answer(self, text: str, reply_markup=None) -> "StubMessage":  # noqa: ANN001
        sent = StubMessage(self.bot, self.bot.next_id)
        self.bot.next_id += 1
        sent.text = text
        self.bot.sent.append(sent.message_id)
        return sent


class StubBot:
    def __init__(self) -> None:
        self.edited: list[int] = []
        self.deleted: list[int] = []
        self.sent: list[int] = []
        self.next_id = 900

    async def delete_message(self, chat_id: int, message_id: int) -> None:
        self.deleted.append(message_id)

    async def edit_message_text(self, **kwargs) -> None:  # noqa: ANN003
        self.edited.append(kwargs["message_id"])


class TestOneScreenPerChat:
    async def test_old_screen_is_removed_when_another_becomes_screen(self) -> None:
        """Нажатие кнопки на другом сообщении убирает прошлый экран.

        Это ровно случай с добавлением кошелька: реплика «кошелёк добавлен»
        приходила отдельным сообщением, и прежний экран с просьбой ввести
        адрес оставался висеть, а рядом появлялась новая панель.
        """
        bot = StubBot()
        first = StubMessage(bot, 101)
        second = StubMessage(bot, 102)

        await ui.safe_edit(first, "меню")
        await ui.safe_edit(second, "панель")

        assert bot.deleted == [101], "прошлый экран не убран"
        assert ui.known_screen(StubChat.id) == 102

    async def test_same_screen_is_not_deleted(self) -> None:
        """Обычный переход по кнопкам экран не трогает — он правится на месте."""
        bot = StubBot()
        screen = StubMessage(bot, 101)

        await ui.safe_edit(screen, "меню")
        await ui.safe_edit(screen, "статистика")

        assert bot.deleted == []
        assert bot.edited == [101, 101]

    async def test_first_screen_is_not_deleted_by_itself(self) -> None:
        """Первый показ: удалять нечего, и это не ошибка."""
        bot = StubBot()
        await ui.safe_edit(StubMessage(bot, 101), "меню")
        assert bot.deleted == []

    async def test_command_edits_the_known_screen(self) -> None:
        """Команда правит тот же экран, а не плодит новые.

        Повторный `/start` обязан править существующий экран: иначе переписка
        превращается в стопку одинаковых меню.
        """
        bot = StubBot()
        await ui.safe_edit(StubMessage(bot, 101), "меню")

        await ui.show_screen(StubMessage(bot, 777), "меню")

        # Правился именно прежний экран, и ровно он: нового сообщения нет.
        assert set(bot.edited) == {101}
        assert bot.sent == [], "команда отправила второе меню"
