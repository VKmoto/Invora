"""Эфемерность сообщений бота: что исчезает и когда.

Требование звучит просто — «лишнее должно исчезать», — но проверять его надо
по шагам, иначе оно тихо откатится при первой же правке обработчика.

Модель такая:

  * **экран** — один на диалог, правится на месте: сколько бы раз человек
    ни нажал «назад», меню остаётся одно;
  * **служебная реплика** — результат действия; живёт до следующего действия,
    и её ровно одна (новая вытесняет прошлую);
  * **сообщение человека**, если оно было частью сценария (адрес, URL, номер
    инвойса), удаляется после того, как его приняли.

Два намеренных исключения — выпущенный API-ключ и webhook-секрет: их
показывают один раз, и их нужно успеть скопировать.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from invora.bot import ui
from tests.bot_fakes import FakeMessage


class TestFakeMatchesTelegram:
    """Заглушка обязана быть НЕ ДОБРЕЕ настоящего объекта.

    Добрая заглушка уже стоила живой аварии: у сообщения в тестах было поле
    `chat_id`, а у настоящего `aiogram.types.Message` его нет — адрес чата
    лежит в `chat.id`. Обработчик оплаты звёздами читал `message.chat_id`,
    тесты проходили, а на сервере падало с AttributeError.
    """

    def test_real_message_has_no_chat_id(self) -> None:
        """Поля считаются по ОБЪЯВЛЕННЫМ у модели: у pydantic-моделей
        `hasattr` на классе обманывает (объявленные поля из класса убраны),
        поэтому спрашиваем `model_fields`.
        """
        from aiogram.types import Message

        assert "chat_id" not in Message.model_fields, (
            "у сообщения появилось поле chat_id — проверьте заглушку и код"
        )
        assert "chat" in Message.model_fields

    def test_fake_message_has_no_chat_id(self) -> None:
        assert not hasattr(FakeMessage(), "chat_id"), (
            "заглушка снова добрее настоящего объекта"
        )
        assert FakeMessage().chat.id == 1

    def test_two_chats_are_distinguishable(self) -> None:
        """Разные чаты задаются через `chat`: другого способа быть не должно."""
        second = FakeMessage()
        second.chat = SimpleNamespace(id=2)

        assert second.chat.id == 2


class TestFinishScenario:
    """Конец сценария с вводом текста: приглашение уходит, итог остаётся."""

    async def test_prompt_screen_is_removed(self) -> None:
        """Иначе приглашение висит рядом с успехом и предлагает сделанное.

        Ошибка находилась на живом использовании по очереди в каждом сценарии:
        кошелёк, адрес пульта, поиск счёта, вебхук, счёт из меню. Здесь
        проверяется сам механизм, а в тестах сценариев — что им пользуются.
        """
        screen = FakeMessage()
        await ui.safe_edit(screen, "Пришлите адрес")
        assert ui.known_screen(screen.chat.id) == screen.message_id

        answer = FakeMessage(message_id=200)
        await ui.finish_scenario(answer, "Готово")

        assert (answer.chat.id, screen.message_id) in answer.bot.deleted
        assert answer.last_sent.text == "Готово"

    async def test_finishing_without_a_screen_is_not_an_error(self) -> None:
        """Сценарий мог начаться с команды: экрана тогда нет вовсе."""
        answer = FakeMessage()

        await ui.finish_scenario(answer, "Готово")

        assert answer.bot.deleted == []
        assert answer.last_sent.text == "Готово"

    async def test_the_result_is_a_notice_not_a_screen(self) -> None:
        """Итог сценария должен исчезнуть при следующем действии."""
        answer = FakeMessage(message_id=200)
        sent = await ui.finish_scenario(answer, "Готово")

        assert sent is not None
        assert ui.known_transient(answer.chat.id) == sent.message_id


class TestTransientNotices:
    async def test_new_notice_removes_the_previous_one(self) -> None:
        message = FakeMessage()
        await ui.say(message, "первое")
        first_id = ui.known_transient(message.chat.id)
        assert first_id is not None

        await ui.say(message, "второе")

        assert message.bot.deleted == [(message.chat.id, first_id)], (
            "прошняя реплика осталась в переписке"
        )

    async def test_only_one_notice_is_remembered(self) -> None:
        message = FakeMessage()
        await ui.say(message, "первое")
        await ui.say(message, "второе")
        await ui.say(message, "третье")

        assert len(message.bot.deleted) == 2, "копятся лишние реплики"

    async def test_navigation_removes_the_notice(self) -> None:
        """Переход по кнопке означает: прошлый результат больше не нужен."""
        message = FakeMessage()
        await ui.say(message, "готово")
        notice_id = ui.known_transient(message.chat.id)

        await ui.safe_edit(message, "экран")

        assert (message.chat.id, notice_id) in message.bot.deleted

    async def test_error_message_is_a_notice_not_a_screen(self) -> None:
        message = FakeMessage()
        await ui.report_error(message, ValueError("что-то пошло не так"))

        assert ui.known_transient(message.chat.id) is not None, (
            "ошибка осталась в переписке навсегда"
        )

    async def test_notice_already_removed_does_not_break_the_scenario(self) -> None:
        """Человек мог удалить реплику сам, а Telegram не даёт удалять старое.

        Ни то, ни другое не повод ломать сценарий, ради которого нажали кнопку.
        """
        message = FakeMessage()
        await ui.say(message, "готово")
        message.bot.fail_delete = True

        await ui.safe_edit(message, "экран")

        assert message.last_edit.text == "экран"


class TestOrderOfOperations:
    """Сначала новое, потом уборка старого: иначе виден пустой чат.

    Живое замечание владельца: при перерисовке меню на полсекунды оставался
    пустой экран с «/start» — между удалением прежнего экрана и отправкой
    нового всегда есть сетевой зазор, и он виден. Проверки ниже смотрят
    на ПОСЛЕДОВАТЕЛЬНОСТЬ вызовов, а не на их состав: списки отправленных
    и удалённых сообщений по отдельности о порядке ничего не говорят.
    """

    async def test_new_screen_is_shown_before_the_old_is_removed(self) -> None:
        message = FakeMessage()
        await ui.restart_screen(message.bot, message.chat.id, "меню 1")
        first = message.bot.sent[-1].message_id

        await ui.restart_screen(message.bot, message.chat.id, "меню 2")
        second = message.bot.sent[-1].message_id

        calls = message.bot.calls
        assert calls.index(("send", second)) < calls.index(("delete", first)), (
            "старый экран убрали раньше, чем показали новый"
        )

    async def test_failed_send_keeps_the_old_screen(self) -> None:
        """Отправка сорвалась — прежний экран остаётся: он лучше пустоты."""
        message = FakeMessage()
        await ui.restart_screen(message.bot, message.chat.id, "меню 1")
        first = message.bot.sent[-1].message_id
        message.bot.fail_send = True

        with pytest.raises(RuntimeError):
            await ui.restart_screen(message.bot, message.chat.id, "меню 2")

        assert ui.known_screen(message.chat.id) == first
        assert message.bot.deleted == [], "экран убрали, хотя новый не показали"

    async def test_new_notice_is_shown_before_the_old_is_removed(self) -> None:
        message = FakeMessage()
        await ui.say(message, "готово 1")
        first = message.message_id

        await ui.say(message, "готово 2")
        second = message.message_id

        calls = message.bot.calls
        assert calls.index(("send", second)) < calls.index(("delete", first)), (
            "прошлую реплику убрали раньше, чем показали новую"
        )
        assert message.sent[-1].text == "готово 2"

    async def test_finish_scenario_shows_the_result_before_removing_the_prompt(
        self,
    ) -> None:
        message = FakeMessage()
        await ui.safe_edit(message, "пришлите адрес")
        prompt = message.message_id

        await ui.finish_scenario(message, "кошелёк добавлен")

        calls = message.bot.calls
        sent = [call for call in calls if call[0] == "send"][-1]
        assert calls.index(sent) < calls.index(("delete", prompt)), (
            "приглашение убрали раньше, чем показали итог"
        )


class TestScreen:
    async def test_repeated_command_edits_the_same_screen(self) -> None:
        """Повторный /start не должен оставлять второе меню."""
        message = FakeMessage()

        await ui.show_screen(message, "меню 1")
        await ui.show_screen(message, "меню 2")

        assert len(message.sent) == 1, "появилось второе меню"
        assert message.bot.edited[-1][2] == "меню 2"

    async def test_screen_is_remembered_per_chat(self) -> None:
        first = FakeMessage()
        second = FakeMessage()
        second.chat = SimpleNamespace(id=2)

        await ui.show_screen(first, "меню 1")
        await ui.show_screen(second, "меню 2")

        assert len(first.sent) == 1
        assert len(second.sent) == 1, "второй чат получил чужой экран"

    async def test_missing_screen_is_sent_again(self) -> None:
        """Экран мог быть удалён вручную — тогда его надо отправить заново."""
        message = FakeMessage()
        await ui.show_screen(message, "меню 1")
        message.bot.fail_edit = True

        await ui.show_screen(message, "меню 2")

        assert len(message.sent) == 2, "экран исчез и не вернулся"

    async def test_navigation_registers_the_screen(self) -> None:
        message = FakeMessage()
        await ui.safe_edit(message, "экран")
        assert ui.known_screen(message.chat.id) == message.message_id


class TestIncomingMessages:
    async def test_consumed_input_is_removed(self) -> None:
        """Введённый адрес после разбора в переписке не нужен."""
        message = FakeMessage(text="TR7NHqjeKQxGTCi8q8ZY4pL8otSzgjLj6t")

        await ui.drop_incoming(message)

        assert message.deleted == 1

    async def test_failed_removal_does_not_break_the_scenario(self) -> None:
        message = FakeMessage()
        message.delete = _failing_delete  # type: ignore[method-assign]

        await ui.drop_incoming(message)  # не должно бросить


async def _failing_delete(self) -> None:  # noqa: ANN001
    raise RuntimeError("Telegram отказал в удалении")


class TestClearedHistory:
    """После очистки переписки бот не должен вечно биться в пустоту.

    ЗАЧЕМ. Живой случай: человек очистил переписку с ботом, и бот завис.
    Причина в памяти процесса: номер «текущего экрана» остаётся от прежней
    переписки, правка падает с «message to edit not found», мы отправляем
    новое сообщение — и это то самое «второе меню», которое владелец увидел.
    Но старый номер не забывался, поэтому КАЖДОЕ следующее действие снова
    пробовало править несуществующее сообщение: лишний отказ, лишний запрос
    к Telegram и ещё одно новое меню вместо обновления одного.
    """

    @staticmethod
    def _fakes():  # noqa: ANN202 — крошечные заглушки внутри проверки
        from aiogram.exceptions import TelegramBadRequest

        class Bot:
            def __init__(self) -> None:
                self.deleted: list[int] = []
                self.edited: list[int] = []

            async def edit_message_text(self, **kwargs):  # noqa: ANN003, ANN202
                self.edited.append(kwargs["message_id"])
                raise TelegramBadRequest(
                    method=None, message="Bad Request: message to edit not found"
                )

            async def delete_message(self, chat_id, message_id):  # noqa: ANN001, ANN202, ARG002
                self.deleted.append(message_id)
                raise TelegramBadRequest(
                    method=None, message="Bad Request: message to delete not found"
                )

        class Message:
            def __init__(self, bot) -> None:  # noqa: ANN001
                self.bot = bot
                self.chat = SimpleNamespace(id=42)
                self.message_id = 999
                self.answers: list[str] = []

            async def edit_text(self, text, reply_markup=None):  # noqa: ANN001, ANN202, ARG002
                raise TelegramBadRequest(
                    method=None, message="Bad Request: message to edit not found"
                )

            async def answer(self, text, reply_markup=None):  # noqa: ANN001, ANN202, ARG002
                self.answers.append(text)
                return Message(self.bot)

        return Bot(), Message

    async def test_stale_screen_is_forgotten(self) -> None:
        ui.reset_transient_tracking()
        bot, Message = self._fakes()
        message = Message(bot)
        known = SimpleNamespace(id=42)
        # Экран из прежней, уже очищенной переписки.
        ui.remember_screen(known.id, 12345)

        await ui.safe_edit(message, "после очистки")

        # Новое сообщение отправлено — старое не отредактировать.
        assert message.answers == ["после очистки"]
        # И номер экрана теперь указывает на ЖИВОЕ сообщение, а не на прежнее.
        assert ui.known_screen(known.id) != 12345

    async def test_second_action_does_not_retry_the_dead_screen(self) -> None:
        ui.reset_transient_tracking()
        bot, Message = self._fakes()
        message = Message(bot)
        ui.remember_screen(42, 12345)

        await ui.safe_edit(message, "первое")
        bot.edited.clear()
        bot.deleted.clear()
        await ui.safe_edit(message, "второе")

        # Ни одной попытки править или удалять 12345: он забыт.
        assert 12345 not in bot.edited
        assert 12345 not in bot.deleted


class TestReset:
    def test_reset_forgets_everything(self) -> None:
        ui.remember_transient(1, 10)
        ui.remember_screen(1, 20)

        ui.reset_transient_tracking()

        assert ui.known_transient(1) is None
        assert ui.known_screen(1) is None


@pytest.mark.parametrize("value", ["", "   "])
def test_alert_is_limited(value: str) -> None:
    """Telegram ограничивает всплывающий ответ 200 символами."""
    assert len(value[: ui.ALERT_LIMIT]) <= 190
