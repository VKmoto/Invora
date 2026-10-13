"""Статистика мерчанта и последние платежи."""

from __future__ import annotations

from aiogram import F, Router
from aiogram.types import CallbackQuery
from sqlalchemy.ext.asyncio import AsyncSession

from invora.bot import keyboards, texts, ui
from invora.db.models import Merchant
from invora.services.merchants import merchant_stats, recent_payments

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


@router.callback_query(F.data == "menu:payments")
async def show_payments(
    callback: CallbackQuery, session: AsyncSession, merchant: Merchant
) -> None:
    rows = await recent_payments(session, merchant)
    if callback.message is not None:
        await ui.safe_edit(
            callback.message, texts.recent_payments_text(rows), keyboards.back_to_menu()
        )
    await callback.answer()
