"""Настройка вебхука: URL и секрет подписи."""

from __future__ import annotations

from aiogram import F, Router
from aiogram.filters import StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message
from sqlalchemy.ext.asyncio import AsyncSession

from invora.bot import keyboards, texts, ui
from invora.bot.states import WebhookForm
from invora.core.security import SecretBox
from invora.db.models import Merchant
from invora.services.merchants import (
    MerchantError,
    get_webhook_secret,
    rotate_webhook_secret,
    set_webhook,
)

router = Router(name="webhook")

URL_PROMPT = (
    "Пришлите <b>HTTPS</b>-адрес, на который отправлять события.\n\n"
    "Пример: <code>https://bot.example.com/invora/webhook</code>\n\n"
    "Адрес проверяется сразу: только HTTPS, без редиректов, не во внутреннюю "
    "сеть. Так лучше — иначе вы бы узнали о проблеме только по отсутствию "
    "уведомлений о платежах."
)


async def _render(
    callback: CallbackQuery, merchant: Merchant, *, secret: str | None = None
) -> None:
    if callback.message is not None:
        await ui.safe_edit(
            callback.message,
            texts.webhook_text(merchant, secret=None),
            keyboards.webhook_menu(merchant),
        )
        if secret:
            # Секрет отдельным сообщением: он должен остаться в истории.
            await callback.message.answer(texts.webhook_text(merchant, secret=secret))


@router.callback_query(F.data == "menu:webhook")
async def show_webhook(
    callback: CallbackQuery, merchant: Merchant, state: FSMContext
) -> None:
    await state.clear()
    await _render(callback, merchant)
    await callback.answer()


@router.callback_query(F.data == "hook:set")
async def ask_url(callback: CallbackQuery, state: FSMContext) -> None:
    await state.set_state(WebhookForm.url)
    if callback.message is not None:
        await ui.safe_edit(callback.message, URL_PROMPT, keyboards.cancel_only())
    await callback.answer()


@router.message(StateFilter(WebhookForm.url), F.text, ~F.text.startswith("/"))
async def receive_url(
    message: Message,
    state: FSMContext,
    session: AsyncSession,
    merchant: Merchant,
    secret_box: SecretBox,
) -> None:
    try:
        setup = await set_webhook(
            session, merchant, url=message.text or "", secret_box=secret_box
        )
    except MerchantError as exc:
        await message.answer(
            f"{texts.error_text(str(exc))}\n\nПришлите другой URL или нажмите «Отмена».",
            reply_markup=keyboards.cancel_only(),
        )
        return

    await state.clear()
    await message.answer(
        texts.webhook_text(merchant, secret=setup.secret if setup else None),
        reply_markup=keyboards.webhook_menu(merchant),
    )


@router.callback_query(F.data == "hook:rotate")
async def rotate(
    callback: CallbackQuery,
    session: AsyncSession,
    merchant: Merchant,
    secret_box: SecretBox,
) -> None:
    secret = await rotate_webhook_secret(session, merchant, secret_box=secret_box)
    await _render(callback, merchant, secret=secret)
    await callback.answer("Секрет сменён — обновите его в своём боте")


@router.callback_query(F.data == "hook:show")
async def show_secret(
    callback: CallbackQuery, merchant: Merchant, secret_box: SecretBox
) -> None:
    """Показать действующий секрет владельцу.

    Доступ уже подтверждён Telegram ID, а секрет нужен для проверки подписи.
    В API он не отдаётся и в логах не появляется.
    """
    secret = await get_webhook_secret(merchant, secret_box=secret_box)
    if secret is None:
        await ui.alert(callback, "Секрет ещё не создан — укажите URL вебхука")
        return
    await _render(callback, merchant, secret=secret)
    await callback.answer()


@router.callback_query(F.data == "hook:clear")
async def clear(
    callback: CallbackQuery,
    session: AsyncSession,
    merchant: Merchant,
    secret_box: SecretBox,
) -> None:
    await set_webhook(session, merchant, url=None, secret_box=secret_box)
    await _render(callback, merchant)
    await callback.answer("Доставка уведомлений отключена")
