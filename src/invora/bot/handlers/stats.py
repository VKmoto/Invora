"""Статистика мерчанта.

Список платежей и карточки счетов переехали в `payments`: у них своё
состояние ввода и своё листание, и держать это рядом со сводкой значило бы
смешивать редкий экран с тем, который открывают после каждой жалобы клиента.
"""

from __future__ import annotations

from aiogram import F, Router
from aiogram.types import CallbackQuery
from sqlalchemy.ext.asyncio import AsyncSession

from invora.bot import keyboards, texts, ui
from invora.db.models import Merchant
from invora.services.merchants import merchant_stats

router = Router(name="stats")


@router.callback_query(F.data == "menu:stats")
async def show_stats(
    callback: CallbackQuery, session: AsyncSession, merchant: Merchant
) -> None:
    stats = await merchant_stats(session, merchant)
    if callback.message is not None:
        await ui.safe_edit(
            callback.message, texts.stats_text(stats), keyboards.back_to_menu()
        )
    await callback.answer()
