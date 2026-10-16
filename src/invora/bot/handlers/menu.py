"""Главное меню, /start и справка."""

from __future__ import annotations

from aiogram import F, Router
from aiogram.filters import Command, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message
from sqlalchemy.ext.asyncio import AsyncSession

from invora.bot import keyboards, texts, ui
from invora.bot.locales import t
from invora.db.models import Merchant
from invora.services.merchants import merchant_stats

router = Router(name="menu")


async def _render_main(
    session: AsyncSession, merchant: Merchant, *, is_admin: bool = False
) -> tuple[str, object]:
    stats = await merchant_stats(session, merchant)
    return texts.main_menu_summary(stats), keyboards.main_menu(admin=is_admin)


@router.message(CommandStart())
async def cmd_start(
    message: Message,
    session: AsyncSession,
    merchant: Merchant,
    merchant_created: bool,
    state: FSMContext,
    is_admin: bool,
) -> None:
    await state.clear()
    # Команда — это тоже введённые данные: после неё в переписке остаётся
    # ровно один экран, а не «/start» и меню под ним.
    await ui.drop_incoming(message)
    if merchant_created:
        await ui.show_screen(
            message,
            texts.welcome(merchant, created=True),
            keyboards.main_menu(admin=is_admin),
        )
        return
    text, markup = await _render_main(session, merchant, is_admin=is_admin)
    await ui.show_screen(message, text, markup)


@router.message(Command("help"))
async def cmd_help(message: Message, state: FSMContext) -> None:
    await state.clear()
    await ui.drop_incoming(message)
    await ui.show_screen(
        message, texts.help_text(), keyboards.back_to_menu()
    )


@router.message(Command("menu"))
async def cmd_menu(
    message: Message,
    session: AsyncSession,
    merchant: Merchant,
    state: FSMContext,
    is_admin: bool,
) -> None:
    await state.clear()
    await ui.drop_incoming(message)
    text, markup = await _render_main(session, merchant, is_admin=is_admin)
    await ui.show_screen(message, text, markup)


@router.callback_query(F.data == "menu:main")
async def show_main(
    callback: CallbackQuery,
    session: AsyncSession,
    merchant: Merchant,
    state: FSMContext,
    is_admin: bool,
) -> None:
    await state.clear()
    text, markup = await _render_main(session, merchant, is_admin=is_admin)
    if callback.message is not None:
        await ui.safe_edit(callback.message, text, markup)
    await callback.answer()


@router.callback_query(F.data == "menu:help")
async def show_help(callback: CallbackQuery) -> None:
    if callback.message is not None:
        await ui.safe_edit(callback.message, texts.help_text(), keyboards.help_menu())
    await callback.answer()


@router.callback_query(F.data == "nav:cancel")
async def cancel(
    callback: CallbackQuery,
    session: AsyncSession,
    merchant: Merchant,
    state: FSMContext,
    is_admin: bool,
) -> None:
    """Отмена сценария: состояние сброшено, показано главное меню.

    `is_admin` здесь обязателен. Без него меню собиралось заново «как для
    обычного мерчанта», и кнопка «🛠 Пульт» пропадала с экрана владельца —
    найдено на живом использовании после отмены сценария выставления счёта.
    Сценариев с кнопкой «Отмена» много, и все они идут сюда: одно забытое
    значение по умолчанию — и владелец теряет доступ к панте, не понимая,
    что произошло.
    """
    await state.clear()
    text, markup = await _render_main(session, merchant, is_admin=is_admin)
    if callback.message is not None:
        await ui.safe_edit(callback.message, text, markup)
    await callback.answer(t("alert.cancelled"))
