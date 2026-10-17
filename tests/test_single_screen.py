"""Независимая проверка инварианта: экран в чате ОДИН.

Проверяется не «код так задуман», а поведение на живых путях, где раньше
возникало второе меню:

1. нажали кнопку на сообщении, которое нельзя отредактировать
   (слишком старое / удалённое) — бот отправляет новый экран и УБИРАЕТ нажатый;
2. нажали `/start` дважды — в чате остаётся один экран;
3. `menu:main` на живом сообщении — правится, второго не появляется.

Плюс статическая проверка: ни один обработчик не показывает экран с клавиатурой
через `answer`/`say` в обход единственного пути.
"""

from __future__ import annotations

import ast
import pathlib
from types import SimpleNamespace

import pytest
from aiogram.exceptions import TelegramBadRequest

from invora.bot import ui
from tests.bot_fakes import FakeBot, FakeMessage


class UneditableMessage(FakeMessage):
    """Сообщение, которое Telegram уже не даёт править."""

    async def edit_text(self, text: str, reply_markup=None, **kwargs):  # noqa: ANN001, ANN202, ARG002
        raise TelegramBadRequest(
            method=None, message="Bad Request: message can't be edited"
        )


@pytest.fixture(autouse=True)
def _clean() -> None:
    ui.reset_transient_tracking()


class TestSingleScreen:
    async def test_uneditable_message_is_removed_and_new_screen_sent(self) -> None:
        """Главный случай второго меню: старое не отредактировать.

        До исправления бот отправлял новый экран и ОСТАВЛЯЛ нажатый — в чате
        оказывались два одинаковых меню, и дальше начинался разбор
        «бот не отвечает».
        """
        message = UneditableMessage(message_id=500)

        await ui.safe_edit(message, "меню", None)

        assert message.sent, "новый экран не отправлен"
        assert (message.chat.id, 500) in message.bot.deleted, (
            "нажатое сообщение осталось — это и есть второе меню"
        )

    async def test_edited_message_is_not_deleted(self) -> None:
        """Когда правка удалась, удалять нечего: экран уже один."""
        message = FakeMessage(message_id=600)

        await ui.safe_edit(message, "меню", None)

        assert message.edits, "правка не выполнена"
        assert (message.chat.id, 600) not in message.bot.deleted

    async def test_restart_screen_leaves_no_previous_screen(self) -> None:
        bot = FakeBot()
        ui.remember_screen(1, 700)

        await ui.restart_screen(bot, 1, "меню", None)

        assert (1, 700) in bot.deleted, "прежний экран не убран"
        assert len(bot.sent) == 1


class TestNoHiddenScreenPaths:
    """ГЛАВНОЕ МЕНЮ нельзя показать репликой — только правкой экрана.

    Проверяется именно главное меню: именно его дубль владелец видел как
    «второе начальное меню». Служебные реплики с одной кнопкой «В меню» —
    это другой разговор: они и должны быть отдельным коротким сообщением,
    которое следующее действие убирает. Поэтому запрет узкий и точный.
    """

    #: Методы, которые ДОБАВЛЯЮТ сообщение. Главное меню ими показывать нельзя.
    ADDITIVE = {"say", "answer", "finish_scenario", "report_error"}

    def test_main_menu_is_never_sent_as_a_reply(self) -> None:
        root = pathlib.Path(__file__).resolve().parents[1] / "src" / "invora" / "bot"
        offenders: list[str] = []
        for path in root.rglob("*.py"):
            tree = ast.parse(path.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if not isinstance(node, ast.Call):
                    continue
                func = node.func
                name = func.attr if isinstance(func, ast.Attribute) else ""
                if name not in self.ADDITIVE:
                    continue
                if "keyboards.main_menu(" in ast.unparse(node):
                    offenders.append(f"{path.name}:{node.lineno}")
        assert offenders == [], (
            "главное меню отправлено репликой (появится второе меню): "
            f"{offenders}"
        )
