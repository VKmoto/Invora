"""Управление API-ключами.

Ключ показывается ровно один раз и отправляется отдельным сообщением:
если бы он был текстом редактируемого экрана, после первого же нажатия
«Обновить» владелец потерял бы единственную копию.
"""

from __future__ import annotations

from aiogram import F, Router
from aiogram.types import CallbackQuery
from sqlalchemy.ext.asyncio import AsyncSession

from invora.bot import keyboards, texts, ui
from invora.bot.locales import t
from invora.core.config import Settings
from invora.db.models import Merchant
from invora.services.merchants import (
    MerchantError,
    issue_api_key,
    list_api_keys,
    revoke_api_key,
)

router = Router(name="keys")


async def _render(
    callback: CallbackQuery, session: AsyncSession, merchant: Merchant
) -> None:
    keys = await list_api_keys(session, merchant)
    if callback.message is not None:
        await ui.safe_edit(
            callback.message, texts.keys_text(keys), keyboards.keys_menu(keys)
        )


@router.callback_query(F.data == "menu:keys")
async def show_keys(
    callback: CallbackQuery, session: AsyncSession, merchant: Merchant
) -> None:
    await _render(callback, session, merchant)
    await callback.answer()


@router.callback_query(F.data == "key:issue")
async def issue(
    callback: CallbackQuery,
    session: AsyncSession,
    merchant: Merchant,
    settings: Settings,
) -> None:
    try:
        issued = await issue_api_key(
            session,
            merchant,
            env="live" if settings.is_production else "test",
            label=t("key.source_bot"),
        )
    except MerchantError as exc:
        await ui.alert(callback, str(exc))
        return

    await _render(callback, session, merchant)
    if callback.message is not None:
        # Второе намеренное исключение из правила «служебные сообщения
        # исчезают»: ключ показывается ОДИН раз, и его нужно успеть
        # скопировать. Хранить его больше негде — в базе лежит только хеш.
        await ui.drop_transient(callback.message.bot, callback.message.chat.id)
        await callback.message.answer(texts.key_issued_text(issued.full_key))
    await callback.answer(t("key.issued_alert"))


@router.callback_query(F.data.startswith("key:revoke:"))
async def revoke(
    callback: CallbackQuery, session: AsyncSession, merchant: Merchant
) -> None:
    key_id = int(callback.data.rsplit(":", 1)[1])
    try:
        await revoke_api_key(session, merchant, key_id)
    except MerchantError as exc:
        await ui.alert(callback, str(exc))
        return
    await _render(callback, session, merchant)
    await callback.answer(t("key.revoked"))
