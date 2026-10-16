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


def describe_update(event: TelegramObject) -> str:
    """Короткое описание апдейта для журнала: кнопка, команда или вид события."""
    callback = getattr(event, "data", None)
    if callback:
        return f"кнопка {callback}"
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
        return "сообщение с текстом (не пишется в журнал)"
    return type(event).__name__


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
            session, user.id, title=user.full_name
        )
        # Владельца сервиса приостановка не останавливает: иначе он не сможет
        # снять приостановку — ни с себя, ни с кого-либо ещё. Это не лазейка,
        # а условие восстановления после ошибки.
        if merchant.status is not MerchantStatus.ACTIVE and not is_admin:
            logger.warning("мерчант %s в статусе %s", merchant.id, merchant.status.value)
            # Отвечаем по наличию метода, а не по классу события. Причина
            # прозаичная: в тестах события заменены заглушками, и проверка
            # через isinstance оставляла бы отказ непроверенным — а это ровно
            # то поведение, которое видит приостановленный мерчант.
            answer = getattr(event, "answer", None)
            if callable(answer):
                if isinstance(event, CallbackQuery):
                    await answer("Доступ приостановлен", show_alert=True)
                else:
                    await answer("⛔️ Доступ к сервису приостановлен.")
            return None

        data["merchant"] = merchant
        data["merchant_created"] = created
        return await handler(event, data)
