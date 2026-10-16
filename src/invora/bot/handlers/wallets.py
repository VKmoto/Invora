"""Управление кошельками: список, добавление, отключение."""

from __future__ import annotations

from aiogram import F, Router
from aiogram.filters import StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message
from sqlalchemy.ext.asyncio import AsyncSession

from invora.bot import keyboards, texts, ui
from invora.bot.states import WalletForm
from invora.chains import supported_networks
from invora.db.models import Merchant
from invora.services.merchants import (
    MerchantError,
    add_wallet,
    list_wallets,
    set_wallet_active,
)

router = Router(name="wallets")

ADDRESS_PROMPT = (
    "Пришлите адрес кошелька, на который принимать оплату.\n\n"
    "Для Tron подойдёт любой из двух форматов — <code>T…</code> (base58) "
    "или <code>41…</code> (hex). Адрес будет сохранён в канонической форме, "
    "чтобы платежи не терялись."
)


async def _render(callback: CallbackQuery, session: AsyncSession, merchant: Merchant) -> None:
    wallets = await list_wallets(session, merchant)
    if callback.message is not None:
        await ui.safe_edit(
            callback.message, texts.wallets_text(wallets), keyboards.wallets_menu(wallets)
        )


@router.callback_query(F.data == "menu:wallets")
async def show_wallets(
    callback: CallbackQuery, session: AsyncSession, merchant: Merchant, state: FSMContext
) -> None:
    await state.clear()
    await _render(callback, session, merchant)
    await callback.answer()


@router.callback_query(F.data == "wallet:add")
async def start_add(callback: CallbackQuery, state: FSMContext) -> None:
    await state.set_state(WalletForm.network)
    if callback.message is not None:
        await ui.safe_edit(callback.message, "Выберите сеть:", keyboards.network_choices())
    await callback.answer()


@router.callback_query(F.data == "wallet:cancel")
async def cancel(
    callback: CallbackQuery, session: AsyncSession, merchant: Merchant, state: FSMContext
) -> None:
    await state.clear()
    await _render(callback, session, merchant)
    await callback.answer("Отменено")


@router.callback_query(StateFilter(WalletForm.network), F.data.startswith("wallet:net:"))
async def choose_network(callback: CallbackQuery, state: FSMContext) -> None:
    network = callback.data.rsplit(":", 1)[1]
    # Реестр — единственный источник правды: если сети там нет, дальше идти нельзя.
    if network not in supported_networks():
        await ui.alert(callback, f"Сеть {network} пока не поддерживается")
        return
    await state.update_data(network=network)
    await state.set_state(WalletForm.asset)
    if callback.message is not None:
        await ui.safe_edit(
            callback.message,
            f"Сеть <b>{texts.esc(network.upper())}</b>. Выберите актив:",
            keyboards.asset_choices(network),
        )
    await callback.answer()


@router.callback_query(StateFilter(WalletForm.asset), F.data.startswith("wallet:asset:"))
async def choose_asset(callback: CallbackQuery, state: FSMContext) -> None:
    parts = callback.data.split(":", 3)
    if len(parts) != 4:
        await ui.alert(callback, "Некорректный выбор")
        return
    _, _, network, symbol = parts
    await state.update_data(network=network, asset=symbol)
    await state.set_state(WalletForm.address)
    if callback.message is not None:
        # Подсказка про формат адреса зависит от СЕТИ. Раньше здесь стояла одна
        # общая константа с текстом про Tron, и человек, выбравший TON или BSC,
        # читал инструкцию про форматы Tron — а потом присылал адрес, гадая,
        # подойдёт ли он. Проверено на живом использовании: подсказка была
        # про Tron при выбранной сети TON.
        hints = {
            "tron": (
                "Для Tron подойдёт любой из двух форматов — <code>T…</code> "
                "(base58) или <code>41…</code> (hex). Адрес будет сохранён "
                "в канонической форме, чтобы платежи не терялись."
            ),
            "bsc": (
                "Для BSC пришлите адрес вида <code>0x…</code> — 40 "
                "hex-символов. Регистр не важен: адрес будет сохранён "
                "в нижнем регистре, чтобы платежи не терялись."
            ),
            "ton": (
                "Для TON подойдёт адрес в любой из двух форм — raw "
                "(<code>0:…</code>) или friendly (<code>EQ…</code>, "
                "<code>UQ…</code>). Адрес будет приведён к канонической форме, "
                "чтобы платежи не терялись."
            ),
            "solana": (
                "Для Solana пришлите адрес в base58 — 32–44 символа. "
                "Адрес проверяется до сохранения, чтобы платежи не терялись."
            ),
        }
        hint = hints.get(network, "")
        prompt = "Пришлите адрес кошелька, на который принимать оплату."
        if hint:
            prompt = f"{prompt}\n\n{hint}"
        await ui.safe_edit(callback.message, prompt, keyboards.cancel_only())
    await callback.answer()


@router.message(StateFilter(WalletForm.address), F.text, ~F.text.startswith("/"))
async def receive_address(
    message: Message,
    state: FSMContext,
    session: AsyncSession,
    merchant: Merchant,
) -> None:
    data = await state.get_data()
    network = data.get("network")
    symbol = data.get("asset")
    # Присланный адрес — часть сценария, и после разбора он в переписке
    # не нужен: длинная строка, которая остаётся навсегда и мешает читать.
    await ui.drop_incoming(message)
    if not network or not symbol:
        await state.clear()
        await ui.say(
            message,
            "Сессия устарела, начните заново.",
            reply_markup=keyboards.back_to_menu(),
        )
        return

    try:
        wallet = await add_wallet(
            session,
            merchant,
            network=network,
            asset_symbol=symbol,
            address=message.text or "",
        )
    except MerchantError as exc:
        # Состояние не сбрасываем: пользователь может просто прислать другой адрес.
        await ui.say(
            message,
            f"{texts.error_text(str(exc))}\n\n"
            "Пришлите другой адрес или нажмите «Отмена».",
            reply_markup=keyboards.cancel_only(),
        )
        return

    await state.clear()
    # Экран с просьбой прислать адрес своё отработал: убираем его, иначе он
    # остаётся висеть рядом с сообщением об успехе — два экрана про одно
    # действие. Проверено на живом использовании: так и выглядело.
    if message.bot is not None and message.chat is not None:
        await ui.drop_screen(message.bot, message.chat.id)
    await ui.say(
        message, texts.wallet_added_text(wallet), reply_markup=keyboards.back_to_menu()
    )


@router.callback_query(F.data.startswith("wallet:disable:"))
async def disable_wallet(
    callback: CallbackQuery, session: AsyncSession, merchant: Merchant
) -> None:
    wallet_id = int(callback.data.rsplit(":", 1)[1])
    try:
        await set_wallet_active(session, merchant, wallet_id, active=False)
    except MerchantError as exc:
        await ui.alert(callback, str(exc))
        return
    await _render(callback, session, merchant)
    await callback.answer("Кошелёк отключён")
