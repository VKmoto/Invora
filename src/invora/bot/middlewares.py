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
    """Подложить обработчику мерчанта, соответствующего отправителю."""

    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        session: AsyncSession | None = data.get("session")
        user = data.get("event_from_user")
        if session is None or user is None:
            return await handler(event, data)

        merchant, created = await get_or_create_merchant(
            session, user.id, title=user.full_name
        )
        if merchant.status is not MerchantStatus.ACTIVE:
            logger.warning("мерчант %s в статусе %s", merchant.id, merchant.status.value)
            if isinstance(event, Message):
                await event.answer("⛔️ Доступ к сервису приостановлен.")
            elif isinstance(event, CallbackQuery):
                await event.answer("Доступ приостановлен", show_alert=True)
            return None

        data["merchant"] = merchant
        data["merchant_created"] = created
        return await handler(event, data)
