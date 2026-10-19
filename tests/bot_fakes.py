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
class FakeBot:
    """Заглушка бота: помнит удалённые и отредактированные по номеру сообщения.

    Нужна потому, что правила эфемерности проверяются именно здесь: удалил ли
    бот прошлую служебную реплику, убрал ли сообщение человека, поправил ли
    существующий экран вместо отправки второго меню.
    """

    deleted: list[tuple[int, int]] = field(default_factory=list)
    #: Правки экранов: (chat_id, message_id, содержимое, разметка). Содержимое —
    #: строка или rich-сообщение: экран может быть любого вида, и проверка
    #: должна видеть, какой именно правили и с какими кнопками.
    edited: list[tuple[int, int, Any, Any]] = field(default_factory=list)
    #: Отправленные новые сообщения: их читают проверки `/start` и меню.
    sent: list[Any] = field(default_factory=list)
    #: Отправленные rich-сообщения: (chat_id, содержимое, разметка).
    rich: list[tuple[int, Any, Any]] = field(default_factory=list)
    #: Последовательность вызовов: ("send" | "edit" | "delete" | "rich", номер).
    #:
    #: Нужна проверкам ПОРЯДКА. Списки `sent` и `deleted` независимы, и по ним
    #: не видно, показывали ли новое до того, как убрали старое, — а именно
    #: от этого зависела видимая владельцу вспышка пустого экрана.
    calls: list[tuple[str, int]] = field(default_factory=list)
    #: Выставленные счета Telegram: (chat_id, payload, currency, сумма).
    invoices: list[tuple[int, str, str, int]] = field(default_factory=list)
    #: Полные вызовы выставления счёта: нужны там, где важны заголовок,
    #: описание и состав цен, а не только сумма.
    invoice_calls: list[dict[str, Any]] = field(default_factory=list)
    #: Если задано — выставление счёта падает с этим текстом, как от Telegram.
    fail_invoice: str | None = None
    fail_delete: bool = False
    fail_edit: bool = False
    #: Если задано — отправка нового сообщения падает, как при обрыве сети.
    fail_send: bool = False

    async def send_message(
        self, chat_id: int, text: str, reply_markup: Any = None, **kwargs: Any
    ) -> FakeMessage:
        """Отправка нового сообщения — так работает `ui.restart_screen`.

        Нужна отдельно от `FakeMessage.answer`, потому что безусловный показ
        меню (`/start`) не опирается на сообщение-источник: он отправляет
        новое сообщение прямо в чат. Заглушка обязана уметь то же, иначе
        проверка не увидит, что меню действительно отправлено.
        """
        from types import SimpleNamespace

        if self.fail_send:
            raise RuntimeError("сеть недоступна")
        sent = FakeMessage(text=text, message_id=900 + len(self.sent))
        sent.bot = self
        sent.chat = SimpleNamespace(id=chat_id)
        sent.reply_markup = reply_markup
        self.sent.append(sent)
        self.calls.append(("send", sent.message_id))
        return sent

    async def send_invoice(
        self,
        chat_id: int,
        title: str,
        description: str,
        payload: str,
        currency: str,
        prices: list,
        **kwargs: Any,
    ) -> None:
        from aiogram.exceptions import TelegramBadRequest

        if self.fail_invoice is not None:
            raise TelegramBadRequest(method=None, message=self.fail_invoice)
        amount = prices[0].amount if prices else 0
        self.invoices.append((chat_id, payload, currency, amount))
        self.invoice_calls.append(
            {
                "chat_id": chat_id,
                "title": title,
                "description": description,
                "payload": payload,
                "currency": currency,
                "prices": prices,
            }
        )

    async def delete_message(self, chat_id: int, message_id: int, **kwargs: Any) -> None:
        if self.fail_delete:
            from aiogram.exceptions import TelegramBadRequest

            raise TelegramBadRequest(method=None, message="message to delete not found")
        self.deleted.append((chat_id, message_id))
        self.calls.append(("delete", message_id))

    async def send_rich_message(
        self, chat_id: int, rich_message: Any, reply_markup: Any = None, **kwargs: Any
    ) -> FakeMessage:
        """Отправка rich-сообщения — так `ui` показывает rich-экран и уведомление.

        Отдельный метод, потому что в Bot API это отдельный вызов
        (`sendRichMessage`): обычный `sendMessage` блоки не принимает.
        """
        from types import SimpleNamespace

        if self.fail_send:
            raise RuntimeError("сеть недоступна")
        sent = FakeMessage(text="", message_id=950 + len(self.rich))
        sent.bot = self
        sent.chat = SimpleNamespace(id=chat_id)
        sent.reply_markup = reply_markup
        self.rich.append((chat_id, rich_message, reply_markup))
        self.calls.append(("rich", sent.message_id))
        return sent

    async def edit_message_text(
        self,
        chat_id: int,
        message_id: int,
        text: Any = None,
        reply_markup: Any = None,
        *,
        rich_message: Any = None,
        **kwargs: Any,
    ) -> None:
        if self.fail_edit:
            from aiogram.exceptions import TelegramBadRequest

            raise TelegramBadRequest(method=None, message="message can't be edited")
        self.edited.append(
            (
                chat_id,
                message_id,
                rich_message if rich_message is not None else text,
                reply_markup,
            )
        )
        self.calls.append(("edit", message_id))


@dataclass
class FakeMessage:
    text: str = ""
    user_id: int = 1
    full_name: str = "Тестовый владелец"
    message_id: int = 100
    sent: list[SentMessage] = field(default_factory=list)
    edits: list[SentMessage] = field(default_factory=list)
    deleted: int = 0

    def __post_init__(self) -> None:
        from types import SimpleNamespace

        self.from_user = SimpleNamespace(id=self.user_id, full_name=self.full_name)
        # Адрес чата — ТОЛЬКО через `chat.id`, как у настоящего сообщения
        # aiogram. Поля `chat_id` здесь нет намеренно: заглушка, которая его
        # отдавала, скрыла живую ошибку — обработчик оплаты звёздами читал
        # `message.chat_id`, тесты этого не видели, а на сервере падало
        # с `AttributeError: 'Message' object has no attribute 'chat_id'`.
        self.chat = SimpleNamespace(id=1)
        self.bot = FakeBot()
        self._next_id = self.message_id

    async def answer(self, text: str, reply_markup: Any = None, **kwargs: Any) -> FakeMessage:
        self.sent.append(SentMessage(text=text, markup=reply_markup))
        # Ответ получает свой номер: именно его бот запоминает, чтобы удалить
        # реплику при следующем действии.
        self._next_id += 1
        self.message_id = self._next_id
        child = FakeMessage(
            text=text,
            user_id=self.user_id,
            full_name=self.full_name,
            message_id=self._next_id,
        )
        child.bot = self.bot
        # Ответ — тоже отправка: без этой записи проверки порядка «сначала
        # показать, потом убрать» не увидели бы реплики, отправленные ответом
        # на сообщение (а так работает `ui.say`).
        self.bot.calls.append(("send", self._next_id))
        return child

    async def edit_text(
        self, text: str, reply_markup: Any = None, **kwargs: Any
    ) -> FakeMessage:
        self.edits.append(SentMessage(text=text, markup=reply_markup))
        return self

    async def delete(self) -> None:
        self.deleted += 1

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
        # Нажатие приходит от того же бота, что и сообщение: обработчики
        # выставляют счёт на звёзды через `callback.bot`.
        self.bot = self.message.bot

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
