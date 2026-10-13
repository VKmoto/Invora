"""Заглушки Telegram-объектов для тестов обработчиков.

Обработчики — обычные async-функции, поэтому их можно вызывать напрямую,
передав заглушки вместо настоящих Message и CallbackQuery. Так проверяется
логика сценария без сети и без Telegram.

Чего эти тесты НЕ покрывают: фильтры роутера (какой обработчик выберется для
апдейта). Это проверяется отдельно тестом соответствия callback-данных.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass
class SentMessage:
    text: str
    markup: Any = None


@dataclass
class FakeMessage:
    text: str = ""
    user_id: int = 1
    full_name: str = "Тестовый владелец"
    sent: list[SentMessage] = field(default_factory=list)
    edits: list[SentMessage] = field(default_factory=list)

    def __post_init__(self) -> None:
        from types import SimpleNamespace

        self.from_user = SimpleNamespace(id=self.user_id, full_name=self.full_name)

    async def answer(self, text: str, reply_markup: Any = None, **kwargs: Any) -> FakeMessage:
        self.sent.append(SentMessage(text=text, markup=reply_markup))
        return self

    async def edit_text(
        self, text: str, reply_markup: Any = None, **kwargs: Any
    ) -> FakeMessage:
        self.edits.append(SentMessage(text=text, markup=reply_markup))
        return self

    @property
    def last_sent(self) -> SentMessage:
        assert self.sent, "бот ничего не отправил"
        return self.sent[-1]

    @property
    def last_edit(self) -> SentMessage:
        assert self.edits, "бот ничего не отредактировал"
        return self.edits[-1]


@dataclass
class FakeCallbackQuery:
    data: str = ""
    message: FakeMessage | None = None
    user_id: int = 1
    full_name: str = "Тестовый владелец"
    answers: list[tuple[str | None, bool]] = field(default_factory=list)

    def __post_init__(self) -> None:
        from types import SimpleNamespace

        if self.message is None:
            self.message = FakeMessage(user_id=self.user_id, full_name=self.full_name)
        self.from_user = SimpleNamespace(id=self.user_id, full_name=self.full_name)

    async def answer(
        self, text: str | None = None, show_alert: bool = False, **kwargs: Any
    ) -> None:
        self.answers.append((text, show_alert))

    @property
    def last_answer(self) -> tuple[str | None, bool]:
        assert self.answers, "бот не ответил на нажатие"
        return self.answers[-1]


@dataclass
class FakeState:
    """Замена FSMContext: хранит состояние и данные в памяти."""

    state: Any = None
    data: dict[str, Any] = field(default_factory=dict)
    clear_calls: int = 0

    async def set_state(self, state: Any) -> None:
        self.state = state

    async def get_state(self) -> Any:
        return self.state

    async def update_data(self, **kwargs: Any) -> None:
        self.data.update(kwargs)

    async def get_data(self) -> dict[str, Any]:
        return dict(self.data)

    async def clear(self) -> None:
        self.state = None
        self.data.clear()
        self.clear_calls += 1


def callback_data_of(markup: Any) -> set[str]:
    """Собрать все callback_data из клавиатуры."""
    if markup is None:
        return set()
    result: set[str] = set()
    for row in markup.inline_keyboard:
        for button in row:
            if button.callback_data:
                result.add(button.callback_data)
    return result
