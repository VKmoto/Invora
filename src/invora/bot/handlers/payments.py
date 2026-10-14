"""Платежи и счета: список, поиск по номеру, карточка счёта.

Раздел отвечает на два вопроса мерчанта, которые до него негде было задать:
«дошли ли деньги» и «что с конкретным заказом». Первый закрывается списком
зачислений, второй — карточкой счёта, которую можно переслать покупателю.

Почему отдельный модуль, а не строка в статистике: список счетов и статистика
живут по разным правилам. Статистика — сводка, её смотрят редко; счета смотрят
после каждой жалобы клиента, и им нужны поиск, листание и переход к деталям.
"""

from __future__ import annotations

from aiogram import F, Router
from aiogram.filters import StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message
from sqlalchemy.ext.asyncio import AsyncSession

from invora.bot import keyboards, texts, ui
from invora.bot.states import InvoiceForm
from invora.db.models import Merchant
from invora.services.merchants import (
    MerchantError,
    invoice_card,
    invoice_card_by_public_id,
    payments_count,
    recent_payments,
)

router = Router(name="payments")

#: Сколько платежей на странице. Восемь — чтобы список читался на телефоне
#: без прокрутки и при этом не превращался в простыню.
PER_PAGE = 8


@router.callback_query(F.data == "menu:payments")
async def show_payments(
    callback: CallbackQuery, session: AsyncSession, merchant: Merchant
) -> None:
    await _render_page(callback, session, merchant, page=0)


@router.callback_query(F.data.startswith("pay:list:"))
async def show_page(
    callback: CallbackQuery, session: AsyncSession, merchant: Merchant
) -> None:
    page = _page_of(callback.data.rsplit(":", 1)[1])
    await _render_page(callback, session, merchant, page=page)


@router.callback_query(F.data.startswith("pay:card:"))
async def show_card(
    callback: CallbackQuery, session: AsyncSession, merchant: Merchant
) -> None:
    """Карточка счёта по внутреннему номеру."""
    invoice_id = _id_of(callback.data.rsplit(":", 1)[1])
    try:
        card = await invoice_card(session, merchant, invoice_id=invoice_id)
    except MerchantError as exc:
        await callback.answer(str(exc)[: ui.ALERT_LIMIT], show_alert=True)
        return
    if callback.message is not None:
        await ui.safe_edit(
            callback.message,
            texts.invoice_card_text(card),
            keyboards.invoice_card_menu(invoice_id=card.invoice.id),
        )
    await callback.answer()


@router.callback_query(F.data == "pay:find")
async def ask_number(
    callback: CallbackQuery, state: FSMContext, merchant: Merchant
) -> None:
    """Поиск счёта по номеру, который видит покупатель.

    Номер есть в чеке и в переписке с клиентом, а внутреннего идентификатора
    у мерчанта нет — поэтому искать надо по публичному номеру.

    Кнопка «Отмена» здесь общая, `nav:cancel`: её обрабатывает главное меню
    и заодно сбрасывает состояние поиска. Свой обработчик на ту же кнопку
    завёл бы второе значение для одного действия, и что именно произойдёт,
    зависело бы от порядка подключения модулей.
    """
    await state.set_state(InvoiceForm.search)
    if callback.message is not None:
        await ui.safe_edit(
            callback.message,
            "🔍 <b>Поиск счёта</b>\n\n"
            "Пришлите номер счёта — тот, что видит покупатель.",
            keyboards.cancel_only(),
        )
    await callback.answer()


@router.message(StateFilter(InvoiceForm.search), F.text, ~F.text.startswith("/"))
async def receive_number(
    message: Message,
    state: FSMContext,
    session: AsyncSession,
    merchant: Merchant,
) -> None:
    """Принять номер и показать счёт.

    Состояние НЕ сбрасывается при ошибке: номер легко перепутать или прислать
    неполным, и заставлять человека начинать заново из-за опечатки незачем.
    """
    await ui.drop_incoming(message)
    try:
        card = await invoice_card_by_public_id(session, merchant, message.text or "")
    except MerchantError as exc:
        await ui.say(
            message,
            f"⚠️ {texts.esc(str(exc))}\n\nПришлите другой номер или нажмите «Отмена».",
            reply_markup=keyboards.cancel_only(),
        )
        return
    await state.clear()
    await ui.say(
        message,
        texts.invoice_card_text(card),
        reply_markup=keyboards.invoice_card_menu(invoice_id=card.invoice.id),
    )


async def _render_page(
    callback: CallbackQuery, session: AsyncSession, merchant: Merchant, *, page: int
) -> None:
    total = await payments_count(session, merchant)
    pages = max(1, (total + PER_PAGE - 1) // PER_PAGE)
    page = max(0, min(page, pages - 1))
    rows = await recent_payments(
        session, merchant, limit=PER_PAGE, offset=page * PER_PAGE
    )
    if callback.message is not None:
        await ui.safe_edit(
            callback.message,
            texts.payments_text(rows, page=page, pages=pages, total=total),
            keyboards.payments_menu(rows, page=page, pages=pages),
        )
    await callback.answer()


def _page_of(value: str) -> int:
    """Номер страницы: ограничивается сверху, чтобы offset не улетел."""
    try:
        return max(0, min(int(value), 10_000))
    except (TypeError, ValueError):
        return 0


def _id_of(value: str) -> int:
    """Идентификатор счёта: ограничивается только снизу."""
    try:
        return max(0, int(value))
    except (TypeError, ValueError):
        return 0
