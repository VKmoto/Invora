"""Помощники отправки сообщений.

Правка сообщения падает с TelegramBadRequest, если текст не изменился —
а это штатная ситуация: пользователь нажал ту же кнопку дважды. Без этой
обёртки бот отвечал бы ошибкой в лог вместо тихого «ничего не поменялось».
"""

from __future__ import annotations

import logging

from aiogram.exceptions import TelegramBadRequest
from aiogram.types import CallbackQuery, InlineKeyboardMarkup, Message

from invora.bot import texts

logger = logging.getLogger(__name__)

#: Telegram ограничивает текст всплывающего ответа 200 символами.
ALERT_LIMIT = 190


async def safe_edit(
    message: Message, text: str, markup: InlineKeyboardMarkup | None = None
) -> None:
    try:
        await message.edit_text(text, reply_markup=markup)
    except TelegramBadRequest as exc:
        if "message is not modified" in str(exc):
            return
        # Сообщение могло быть слишком старым для правки — тогда шлём новое.
        if "message can't be edited" in str(exc) or "message to edit not found" in str(exc):
            await message.answer(text, reply_markup=markup)
            return
        raise


async def alert(callback: CallbackQuery, message: str) -> None:
    """Показать причину отказа, не ломая текущий экран."""
    await callback.answer(message[:ALERT_LIMIT], show_alert=True)


async def report_error(target: Message | CallbackQuery, error: Exception) -> None:
    """Единая реакция на доменную ошибку."""
    text = texts.error_text(str(error))
    if isinstance(target, CallbackQuery):
        if target.message is not None:
            await target.message.answer(text)
        await target.answer()
    else:
        await target.answer(text)
