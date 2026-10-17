"""Middleware бота: сессия БД и определение мерчанта.

Мерчант определяется по Telegram ID из апдейта. Отдельного «входа» нет:
владение Telegram-аккаунтом и есть аутентификация. Поэтому же в боте нет
пароля — но и доступа к чужим данным нет: каждый сценарий получает объект
мерчанта и работает только в его границах.

Настройки и шифровальщик секретов в обработчики приходят не отсюда, а через
`workflow_data` диспетчера: они одинаковы для всех апдейтов.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from typing import Any

from aiogram import BaseMiddleware
from aiogram.types import CallbackQuery, Message, TelegramObject
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from invora.i18n import (
    current_language,
    language_of,
    reset_language,
    set_language,
    t,
)
from invora.db.models import Merchant, MerchantStatus
from invora.services.merchants import get_or_create_merchant

logger = logging.getLogger(__name__)


class UpdateLogMiddleware(BaseMiddleware):
    """Записать в журнал начало и конец обработки апдейта.

    ЗАЧЕМ. aiogram пишет только «апдейт обработан, длительность N». Если
    обработчик НЕ ЗАВЕРШИЛСЯ, в журнале нет ничего: не видно даже, какую
    кнопку нажали последней. Ровно на этом мы потеряли время при разборе
    зависания бота: по логам было ясно, что после 16:32:30 бот молчит,
    но что именно он делал — неизвестно. Теперь начало пишется отдельной
    строкой, и строка начала без строки конца сразу называет застрявший
    апдейт.

    В журнал попадает только КНОПКА (callback data) и команда. Текст
    сообщений не пишется: в нём бывают адреса кошельков и URL вебхука,
    а журнал хостинга — не место для данных мерчанта.
    """

    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        logger.info("апдейт начат: %s", describe_update(event))
        return await handler(event, data)


#: Виды апдейтов Telegram, которые мы умеем назвать по-человечески.
_KIND_TITLES = {
    "message": "сообщение",
    "edited_message": "правка сообщения",
    "callback_query": "кнопка",
    "pre_checkout_query": "проверка перед оплатой",
    "inline_query": "запрос в строке",
    "my_chat_member": "членство в чате",
    "chat_member": "членство участника",
    "message_reaction": "реакция",
    "channel_post": "пост в канале",
    "business_message": "сообщение бизнес-чата",
}


def update_kind(event: TelegramObject) -> str | None:
    """Какое поле заполнено в контейнере `Update`: message, callback_query и т. д.

    ПОЧЕМУ НЕ `event.event_type`. У aiogram это свойство БРОСАЕТ исключение,
    если вид апдейта ему незнаком (`UpdateTypeLookupError`), — то есть ровно
    в том случае, ради которого мы и хотим посмотреть. А ещё неизвестный вид
    в журнале нужен целиком: по имени поля видно, что пришло, даже когда
    библиотека такого вида не знает.
    """
    fields = getattr(type(event), "model_fields", None)
    if not isinstance(fields, dict):
        return None
    for name in fields:
        if name == "update_id":
            continue
        if getattr(event, name, None) is not None:
            return name
    return None


def describe_update(event: TelegramObject) -> str:
    """Короткое описание апдейта для журнала: кнопка, команда или вид события.

    ПОЧЕМУ ЗДЕСЬ ДВЕ ВЕТКИ, а не одна. В бой этот код приходит с КОНТЕЙНЕРОМ
    `Update`, а в проверках раньше приходил голый `CallbackQuery`. Функция
    была написана под второе: у `Update` нет ни `.text`, ни `.data`, поэтому
    в живом журнале КАЖДЫЙ апдейт описывался как «Update» — то есть строка
    была бесполезной ровно тогда, когда нужна. Выяснилось это на разборе
    «бот не отвечает на /start»: по журналу нельзя было понять даже, доходят
    ли сообщения. Теперь контейнер разворачивается: берётся заполненное поле
    и описывается уже оно.
    """
    kind = update_kind(event)
    inner = getattr(event, kind, None) if kind else None
    target = inner if inner is not None else event

    title = _KIND_TITLES.get(kind) if kind else None
    if title is None and kind is not None:
        # Незнакомый библиотеке вид: показываем хотя бы имя поля, иначе
        # в журнале снова будет бесполезное «апдейт».
        title = kind

    details = _describe_payload(target)
    sender = _sender_id(inner, event) if inner is not None else None

    label = title or "апдейт"
    if details:
        label = f"{label}: {details}"
    if sender is not None:
        label = f"{label} от {sender}"
    return label


def _describe_payload(event: TelegramObject) -> str:
    """Что именно пришло: команда, кнопка, платёж или текст."""
    callback = getattr(event, "data", None)
    if callback:
        return f"{callback}"
    # Платежи Telegram приходят не текстом: без этих ветвей в журнале было бы
    # просто «Message», и разбирать оплату звёздами пришлось бы наугад.
    if getattr(event, "successful_payment", None) is not None:
        return "платёж Telegram (успешный)"
    if getattr(event, "pre_checkout_query", None) is not None:
        return "проверка перед оплатой Telegram"
    text = (getattr(event, "text", None) or "").strip()
    if text.startswith("/"):
        # Только имя команды: после него может идти аргумент с данными.
        return f"команда {text.split()[0][:32]}"
    if text:
        return "с текстом (не пишется в журнал)"
    return ""


def _sender_id(inner: TelegramObject | None, event: TelegramObject) -> int | None:
    """Кто прислал: по отправителю, а если его нет — по чату."""
    for holder in (inner, event):
        if holder is None:
            continue
        user = getattr(holder, "from_user", None)
        if user is not None and getattr(user, "id", None) is not None:
            return int(user.id)
        chat = getattr(holder, "chat", None)
        if chat is not None and getattr(chat, "id", None) is not None:
            return int(chat.id)
    return None


class LanguageMiddleware(BaseMiddleware):
    """Определить язык интерфейса по языку клиента Telegram.

    СТАВИТСЯ ПЕРЕД ОПРЕДЕЛЕНИЕМ МЕРЧАНТА, и это важно: текст отказа
    («доступ приостановлен») собирается там же, и язык должен быть уже выбран.
    Запоминание языка в базе делает следующий middleware — ему нужен мерчант.

    Правило заказчика: русский — русский, любой другой — английский. Язык
    берётся у ОТПРАВИТЕЛЯ апдейта (`event_from_user`), а не у чата: в личной
    переписке это одно и то же, но не в общем чате.

    Язык ставится в `ContextVar` и живёт до конца обработки этого апдейта.
    Параметром его протаскивать не нужно — иначе пришлось бы менять подписи
    двадцати с лишним обработчиков, а забытое место дало бы русскую кнопку
    в английском меню.
    """

    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        user = data.get("event_from_user")
        code = getattr(user, "language_code", None) if user is not None else None
        # Код языка может прийти и как enum, а не строка: `str()` безопаснее.
        language = language_of(str(code) if code else None)
        token = set_language(language)
        try:
            return await handler(event, data)
        finally:
            # Возврат обязателен: обработка идёт в одной задаче на несколько
            # апдейтов, и незакрытая подстановка перенесла бы английский
            # следующему русскому мерчанту.
            reset_language(token)


class DbSessionMiddleware(BaseMiddleware):
    """Одна сессия БД на апдейт.

    Транзакция коммитится только при нормальном завершении обработчика:
    исключение откатывает частично сделанную работу.
    """

    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._session_factory = session_factory

    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        async with self._session_factory() as session:
            data["session"] = session
            try:
                result = await handler(event, data)
            except Exception:
                await session.rollback()
                raise
            await session.commit()
            return result


class MerchantMiddleware(BaseMiddleware):
    """Подложить обработчику мерчанта, соответствующего отправителю.

    Здесь же определяется, владелец ли это сервиса. Признак идёт обработчикам
    как `is_admin`, и по нему открывается админ-пульт. Список владельцев —
    `INVORA_ADMIN_TELEGRAM_IDS`; пустой список означает, что пульта нет ни
    у кого, и это безопасное состояние по умолчанию.
    """

    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        session: AsyncSession | None = data.get("session")
        user = data.get("event_from_user")
        settings = data.get("settings")
        if session is None or user is None:
            return await handler(event, data)

        admins = set(getattr(settings, "admin_telegram_ids", []) or [])
        is_admin = user.id in admins
        data["is_admin"] = is_admin

        merchant, created = await get_or_create_merchant(
            session,
            user.id,
            title=user.full_name,
            owner_ids=list(settings.admin_telegram_ids or []),
        )
        # Запомнить язык, которым пользуется мерчант. Пишем только при изменении:
        # иначе каждый апдейт порождал бы обновление строки на пустом месте.
        # Здесь, а не в `LanguageMiddleware`, потому что для записи нужен
        # объект мерчанта.
        if merchant.language != current_language():
            merchant.language = current_language()
        # Владельца сервиса приостановка не останавливает: иначе он не сможет
        # снять приостановку — ни с себя, ни с кого-либо ещё. Это не лазейка,
        # а условие восстановления после ошибки.
        if merchant.status is not MerchantStatus.ACTIVE and not is_admin:
            logger.warning("мерчант %s в статусе %s", merchant.id, merchant.status.value)
            # Отвечаем по наличию метода, а не по классу события. Причина
            # прозаичная: в тестах события заменены заглушками, и проверка
            # через isinstance оставляла бы отказ непроверенным — а это ровно
            # то поведение, которое видит приостановленный мерчант.
            # В КОНТЕЙНЕРЕ `Update` НЕТ МЕТОДА `answer`: он есть у сообщения
            # и у нажатия кнопки. Пока middleware отвечал на контейнер, отказ
            # уходил в никуда: человек видел молчание, а в журнале не было ни
            # ошибки, ни строки — ошибки и не было. Нашлось при разборе
            # «бот не отвечает»: и «доступ приостановлен», и любой другой
            # отказ не доходили ни до кого.
            target = (
                getattr(event, "message", None)
                or getattr(event, "callback_query", None)
                or event
            )
            answer = getattr(target, "answer", None)
            # «На проверке» и «приостановлен» — РАЗНЫЕ ответы. Человек, только
            # что пришедший и ещё не проверенный, не должен читать «доступ
            # приостановлен»: он решит, что его заблокировали, и уйдёт. Ему
            # надо знать, что заявка принята и ждёт решения.
            if merchant.status is MerchantStatus.PENDING:
                if callable(answer):
                    if isinstance(target, CallbackQuery):
                        await answer(t("alert.pending_short"), show_alert=True)
                    else:
                        await answer(t("alert.pending"))
                return None
            if callable(answer):
                if isinstance(event, CallbackQuery):
                    await answer(t("alert.suspended_short"), show_alert=True)
                else:
                    await answer(t("alert.suspended"))
            return None

        data["merchant"] = merchant
        data["merchant_created"] = created
        return await handler(event, data)
