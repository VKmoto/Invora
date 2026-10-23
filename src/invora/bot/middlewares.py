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
from aiogram.types import InlineKeyboardMarkup, TelegramObject, Update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from invora.bot import admin_keyboards, admin_texts, keyboards, texts, ui
from invora.bot.states import state_name
from invora.i18n import (
    current_language,
    language_of,
    reset_language,
    set_language,
    t,
)
from invora.db.models import MerchantStatus
from invora.db.session import describe_db_error, is_connection_error
from invora.services.alerts import message_owners
from invora.services.merchants import application_of, get_or_create_merchant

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
        """Сессия на апдейт. Недоступная база — не молчание, а понятный ответ.

        ЧТО БЫЛО. 23.10.2026 управляемая база Amvera перестала отвечать:
        сессию получить нельзя, обработчик не запускается, aiogram пишет
        в журнал трассу, а человек в чате видит тишину. Снаружи это
        неотличимо от «бот умер», хотя бот жив и ему просто нечего ответить.

        ЧТО СТАЛО. Ошибка связи ловится здесь и превращается в короткий
        ответ «сервис временно недоступен». Ответ отправляется прямо
        в Telegram и базы не касается — именно поэтому он возможен.
        Настоящие ошибки (не связь) пробрасываются как раньше: их должен
        видеть журнал со стеком.
        """
        target = _explain_to(event)
        try:
            async with self._session_factory() as session:
                data["session"] = session
                try:
                    result = await handler(event, data)
                except Exception:
                    await session.rollback()
                    raise
                await session.commit()
                return result
        except Exception as exc:
            if not is_connection_error(exc):
                raise
            logger.warning(
                "база недоступна, апдейт не обработан (%s)",
                describe_db_error(exc),
            )
            await _say_outage(target)
            return None


class MerchantMiddleware(BaseMiddleware):
    """Подложить обработчику мерчанта, соответствующего отправителю.

    Здесь же определяется, владелец ли это сервиса. Признак идёт обработчикам
    как `is_admin`, и по нему открывается админ-пульт. Список владельцев —
    `INVORA_ADMIN_TELEGRAM_IDS`; пустой список означает, что пульта нет ни
    у кого, и это безопасное состояние по умолчанию.

    ДО ОДОБРЕНИЯ ДОСТУПНО РОВНО ОДНО — ФОРМА ЗАЯВКИ, и это исключение
    осознанное. Мерчант в статусах «ждёт проверки» и «отклонён» не должен
    попасть ни в меню, ни в кошелёк, ни в счёт: там ему нечего делать, а
    каждая кнопка вела бы в отказ. Но и запирать его на глухом экране нельзя —
    без заявки владельцу нечего проверять. Поэтому апдейты формы пропускаются,
    а всё остальное получает один экран с одной кнопкой.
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
        # Новый человек без доступа — сразу сказать владельцу. Одно сообщение
        # на мерчанта, при создании записи: это ответ на вопрос «не появился
        # ли кто-то», который владелец иначе проверяет сам каждые полчаса.
        if created and merchant.status is MerchantStatus.PENDING:
            await _announce_new_merchant(session, data.get("bot"), settings, merchant)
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
            target = _explain_to(event)
            state = data.get("state")
            if merchant.status in (MerchantStatus.PENDING, MerchantStatus.REJECTED):
                if await _application_update(target, state):
                    data["merchant"] = merchant
                    data["merchant_created"] = created
                    return await handler(event, data)
                await _drop_form_state(state, APPLICATION_STATE_GROUP)
                logger.info(
                    "экран заявки: мерчант %s в статусе %s",
                    merchant.id,
                    merchant.status.value,
                )
                await _show_gate(
                    target,
                    texts.application_gate_text(merchant),
                    keyboards.application_entry(
                        filled=application_of(merchant).complete,
                        rejected=merchant.status is MerchantStatus.REJECTED,
                    ),
                )
                return None

            # ПРИОСТАНОВЛЕННЫЙ МОЖЕТ НАПИСАТЬ. Пауза «до выяснения» без этого
            # была бы молчанием с обеих сторон: владелец поставил на паузу,
            # а человек видит замороженного бота и не может даже спросить,
            # что случилось. Пропускаем ровно поддержку и отмену её сценария.
            if merchant.status is MerchantStatus.SUSPENDED and await _support_update(
                target, state
            ):
                data["merchant"] = merchant
                data["merchant_created"] = created
                return await handler(event, data)
            await _drop_form_state(state, SUPPORT_STATE_GROUP)
            logger.info("экран паузы: мерчант %s", merchant.id)
            await _show_gate(
                target, texts.access_gate_text(), keyboards.support_button()
            )
            return None

        data["merchant"] = merchant
        data["merchant_created"] = created
        return await handler(event, data)


async def _announce_new_merchant(session, bot, settings, merchant) -> None:  # noqa: ANN001
    """Сказать владельцу, что пришёл новый человек.

    Отправка обёрнута в try: регистрация важнее уведомления. Если Telegram
    отказал, человек всё равно попадает в очередь, а строка о неудаче
    остаётся в журнале — по ней видно, что уведомления не было.
    """
    try:
        await message_owners(
            session,
            bot,
            owner_ids=list(getattr(settings, "admin_telegram_ids", []) or []),
            build=lambda: (
                admin_texts.new_merchant_notice(merchant),
                admin_keyboards.pending_jump(),
            ),
        )
    except Exception as exc:  # noqa: BLE001 — уведомление не отменяет регистрацию
        logger.warning(
            "уведомление о новом мерчанте %s не отправлено: %s", merchant.id, exc
        )


#: Префикс callback-данных формы заявки. Один на все её кнопки, чтобы
#: middleware решал «пропустить» по одному признаку, а не по списку действий.
APPLICATION_CALLBACK_PREFIX = "app:"

#: Группы состояний, которые middleware узнаёт по имени. Литералы, а не импорт
#: классов: проверять нужно ИМЯ, пришедшее строкой из хранилища состояний.
APPLICATION_STATE_GROUP = "ApplicationForm"
SUPPORT_STATE_GROUP = "SupportForm"

#: Кнопки, доступные приостановленному: поддержка и отмена её сценария.
#: Список короткий намеренно — это дверь наружу, а не второй интерфейс.
SUPPORT_CALLBACKS = frozenset({"menu:support", "nav:cancel"})


def _explain_to(event: TelegramObject) -> TelegramObject:
    """Кому отвечать: сообщению или нажатию, а не контейнеру `Update`.

    В работе middleware получает именно контейнер, в проверках — сразу
    сообщение или нажатие. Разворачиваем только контейнер: у нажатия есть
    поле `message`, и «взять первое заполненное» ответило бы сообщению
    вместо нажатия — то есть тостом там, где нужен экран, и наоборот.
    """
    if isinstance(event, Update):
        kind = update_kind(event)
        inner = getattr(event, kind, None) if kind else None
        if inner is not None:
            return inner
    return event


def _is_press(target: TelegramObject) -> bool:
    """Нажатие ли это кнопки (а не сообщение)."""
    return getattr(target, "message", None) is not None and hasattr(target, "data")


def _in_group(value: object, group: str) -> bool:
    return state_name(value).startswith(f"{group}:")


async def _state_of(state: object) -> str:
    """Текущее состояние диалога строкой; пустая строка — состояния нет.

    `FSMContext` отдаёт строку, заглушки в проверках — объект `State`;
    `state_name` приводит и то, и другое к одному виду.
    """
    getter = getattr(state, "get_state", None)
    if not callable(getter):
        return ""
    return state_name(await getter())


def _text_passes(target: object) -> bool:
    """Текст, который относится к сценарию: не команда.

    Команда (`/start`, `/help`) сценарий сбрасывает, а не продолжает: иначе
    `/start` посреди заполнения уводил бы в меню, которого нет.
    """
    text = getattr(target, "text", None)
    return not (isinstance(text, str) and text.startswith("/"))


async def _application_update(target: object, state: object) -> bool:
    """Относится ли апдейт к форме заявки — единственному, что доступно до одобрения.

    Два пути, и оба нужны. Нажатие узнаётся по префиксу кнопок. Текст узнаётся
    по состоянию диалога: человек отвечает на вопрос формы, и никакого
    callback в таком апдейте нет.
    """
    data = getattr(target, "data", None)
    if isinstance(data, str) and data.startswith(APPLICATION_CALLBACK_PREFIX):
        return True
    if not _in_group(await _state_of(state), APPLICATION_STATE_GROUP):
        return False
    return _text_passes(target)


async def _support_update(target: object, state: object) -> bool:
    """Относится ли апдейт к поддержке — единственному, что доступно на паузе."""
    data = getattr(target, "data", None)
    if isinstance(data, str) and data in SUPPORT_CALLBACKS:
        return True
    if not _in_group(await _state_of(state), SUPPORT_STATE_GROUP):
        return False
    return _text_passes(target)


async def _drop_form_state(state: object, group: str) -> None:
    """Сбросить сценарий, если апдейт его не касается.

    Без сброса человек, нажавший `/start` посреди заполнения, оставался бы
    в состоянии вопроса: следующее обычное сообщение молча ушло бы в поле,
    которого он уже не заполняет, а на экране об этом ни слова.
    """
    if not _in_group(await _state_of(state), group):
        return
    clearer = getattr(state, "clear", None)
    if callable(clearer):
        await clearer()


async def _show_gate(target: object, text: str, markup: InlineKeyboardMarkup) -> None:
    """Показать экран состояния: правим нажатое сообщение или отправляем новый.

    Нажатие правит ТО ЖЕ сообщение и гасит «крутилку», а сообщение человека
    убирается. Экран состояния не должен копиться стопкой: «доступ
    приостановлен» пять раз подряд читается как поломка.
    """
    message = getattr(target, "message", None)
    if _is_press(target) and message is not None:
        await ui.safe_edit(message, text, markup)
        answer = getattr(target, "answer", None)
        if callable(answer):
            await answer()
        return
    await ui.drop_incoming(target)
    await ui.show_screen(target, text, markup)


async def _say_outage(target: object) -> None:
    """Сказать человеку, что сервис недоступен, НЕ трогая базу.

    Нажатие получает всплывающий ответ — он не занимает места в переписке
    и не мешает, если человек нажмёт ещё раз. Сообщение получает обычный
    ответ: на него человек смотрит.

    Экран не перерисовываем: его состояние живёт в базе, которой сейчас нет,
    а рисовать «меню по памяти» значит показать неправду.
    """
    text = t("bot.outage")
    if _is_press(target):
        answer = getattr(target, "answer", None)
        if callable(answer):
            await answer(text[: ui.ALERT_LIMIT], show_alert=True)
        return
    answer = getattr(target, "answer", None)
    if callable(answer):
        await answer(text)
