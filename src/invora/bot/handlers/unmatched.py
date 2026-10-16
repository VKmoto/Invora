"""Несопоставленные платежи: просмотр и ручная привязка к инвойсу.

Раздел обязателен, а не «на будущее»: при атрибуции по уникальной сумме
плательщик может её округлить, и такой перевод нельзя ни зачислить наугад,
ни потерять — деньги уже на адресе мерчанта.
"""

from __future__ import annotations

from aiogram import F, Router
from aiogram.filters import StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message
from sqlalchemy.ext.asyncio import AsyncSession

from invora.bot import keyboards, texts, ui
from invora.bot.locales import t
from invora.bot.states import UnmatchedForm
from invora.db.models import Merchant
from invora.services.merchants import (
    MerchantError,
    bind_unmatched,
    list_unmatched,
    list_wallets,
)

router = Router(name="unmatched")

#: Приглашение прислать номер инвойса. Функцией, а не константой: текст
#: зависит от языка, который выбирается на каждый апдейт.
def invoice_prompt() -> str:
    return t("unm.prompt")


async def _render(
    callback: CallbackQuery, session: AsyncSession, merchant: Merchant
) -> None:
    transfers = await list_unmatched(session, merchant)
    wallets = {
        wallet.id: wallet
        for wallet in await list_wallets(session, merchant, active_only=False)
    }
    if callback.message is not None:
        await ui.safe_edit(
            callback.message,
            texts.unmatched_text(transfers, wallets),
            keyboards.unmatched_menu(transfers),
        )


@router.callback_query(F.data == "menu:unmatched")
async def show_unmatched(
    callback: CallbackQuery, session: AsyncSession, merchant: Merchant, state: FSMContext
) -> None:
    await state.clear()
    await _render(callback, session, merchant)
    await callback.answer()


@router.callback_query(F.data.startswith("unm:bind:"))
async def start_bind(callback: CallbackQuery, state: FSMContext) -> None:
    try:
        transfer_id = int(callback.data.rsplit(":", 1)[1])
    except ValueError:
        await ui.alert(callback, t("alert.bad_transfer"))
        return
    await state.set_state(UnmatchedForm.invoice)
    await state.update_data(unmatched_id=transfer_id)
    if callback.message is not None:
        await ui.safe_edit(
            callback.message,
            t("unm.card", number=transfer_id, prompt=invoice_prompt()),
            keyboards.cancel_only(),
        )
    await callback.answer()


@router.message(StateFilter(UnmatchedForm.invoice), F.text, ~F.text.startswith("/"))
async def receive_invoice(
    message: Message,
    state: FSMContext,
    session: AsyncSession,
    merchant: Merchant,
) -> None:
    data = await state.get_data()
    unmatched_id = data.get("unmatched_id")
    # Присланный номер инвойса — часть сценария: после разбора он не нужен.
    await ui.drop_incoming(message)
    if unmatched_id is None:
        await state.clear()
        await ui.finish_scenario(
            message,
            t("alert.session_expired"),
            reply_markup=keyboards.back_to_menu(),
        )
        return

    try:
        transfer, invoice, kind = await bind_unmatched(
            session,
            merchant,
            unmatched_id=int(unmatched_id),
            invoice_public_id=message.text or "",
        )
    except MerchantError as exc:
        await ui.say(
            message,
            texts.error_text(str(exc)) + t("unm.retry"),
            reply_markup=keyboards.cancel_only(),
        )
        return

    await state.clear()
    # Приглашение «пришлите ID инвойса» было экраном: убираем его и
    # показываем итог привязки.
    await ui.finish_scenario(
        message,
        texts.unmatched_bound_text(transfer, invoice, kind),
        reply_markup=keyboards.back_to_menu(),
    )
