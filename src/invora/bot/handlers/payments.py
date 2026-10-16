"""Платежи и счета: список, поиск по номеру, карточка счёта.

Раздел отвечает на два вопроса мерчанта, которые до него негде было задать:
«дошли ли деньги» и «что с конкретным заказом». Первый закрывается списком
зачислений, второй — карточкой счёта, которую можно переслать покупателю.

Почему отдельный модуль, а не строка в статистике: список счетов и статистика
живут по разным правилам. Статистика — сводка, её смотрят редко; счета смотрят
после каждой жалобы клиента, и им нужны поиск, листание и переход к деталям.
"""

from __future__ import annotations

from decimal import Decimal

from aiogram import F, Router
from aiogram.filters import StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message
from sqlalchemy.ext.asyncio import AsyncSession

from invora.bot import keyboards, texts, ui
from invora.bot.states import InvoiceForm
from invora.core.assets import UnknownAsset, get_asset
from invora.core.config import Settings
from invora.core.money import to_raw
from invora.db.models import InvoiceStatus, Merchant
from invora.services.invoices import InvoiceError, cancel_invoice, create_invoice
from invora.services.merchants import (
    MerchantError,
    invoice_card,
    invoice_card_by_public_id,
    list_wallets,
    payments_count,
    recent_payments,
)

router = Router(name="payments")

#: Сколько платежей на странице. Восемь — чтобы список читался на телефоне
#: без прокрутки и при этом не превращался в простыню.
PER_PAGE = 8

#: Сумма тестового платежа. Минимальная осмысленная: проверка стоит денег
#: самого мерчанта, и она не должна быть обременительной.
DEMO_AMOUNT = Decimal("0.01")

#: Срок жизни тестового счёта: полчаса, чтобы успеть оплатить и увидеть.
DEMO_TTL_SECONDS = 1800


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
            _card_markup(card),
        )
    await callback.answer()


@router.callback_query(F.data.startswith("pay:cancel_ask:"))
async def ask_cancel(
    callback: CallbackQuery, session: AsyncSession, merchant: Merchant
) -> None:
    """Спросить подтверждение перед отменой счёта."""
    invoice_id = _id_of(callback.data.rsplit(":", 1)[1])
    try:
        card = await invoice_card(session, merchant, invoice_id=invoice_id)
    except MerchantError as exc:
        await callback.answer(str(exc)[: ui.ALERT_LIMIT], show_alert=True)
        return
    if card.invoice.status is not InvoiceStatus.PENDING:
        # Состояние изменилось между показом карточки и нажатием: у счёта
        # с пришедшими деньгами отмена разорвала бы связь с платежом.
        await callback.answer(
            "Отменить можно только счёт, который ждёт оплату: обновите карточку",
            show_alert=True,
        )
        return
    if callback.message is not None:
        await ui.safe_edit(
            callback.message,
            texts.invoice_cancel_ask_text(card),
            keyboards.invoice_cancel_confirm(invoice_id=card.invoice.id),
        )
    await callback.answer()


@router.callback_query(F.data.startswith("pay:cancel:"))
async def cancel_card(
    callback: CallbackQuery, session: AsyncSession, merchant: Merchant
) -> None:
    """Отменить счёт и показать карточку уже в новом состоянии."""
    invoice_id = _id_of(callback.data.rsplit(":", 1)[1])
    try:
        card = await invoice_card(session, merchant, invoice_id=invoice_id)
    except MerchantError as exc:
        await callback.answer(str(exc)[: ui.ALERT_LIMIT], show_alert=True)
        return
    try:
        await cancel_invoice(session, card.invoice)
    except InvoiceError as exc:
        await callback.answer(str(exc)[: ui.ALERT_LIMIT], show_alert=True)
        return
    # Карточка перечитывается: показывать состояние, которого уже нет, нельзя.
    card = await invoice_card(session, merchant, invoice_id=invoice_id)
    if callback.message is not None:
        await ui.safe_edit(
            callback.message,
            texts.invoice_card_text(card),
            _card_markup(card),
        )
    await callback.answer("Счёт отменён")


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
        reply_markup=_card_markup(card),
    )


@router.callback_query(F.data == "menu:demo")
async def start_demo(
    callback: CallbackQuery,
    session: AsyncSession,
    merchant: Merchant,
    settings: Settings,
) -> None:
    """Провести мерчанта через живой платёж целиком.

    Зачем это в боте: увидеть цикл своими глазами — единственный способ
    поверить, что интеграция соберётся. До этого мерчант должен был сначала
    написать код, чтобы узнать, работает ли сервис. Счёт настоящий, на
    минимальную сумму, и платит он сам себе — на свой же адрес.
    """
    if callback.message is None:
        await callback.answer("Недоступно", show_alert=True)
        return
    wallets = await list_wallets(session, merchant)
    if not wallets:
        await callback.answer("Сначала добавьте кошелёк", show_alert=True)
        await ui.safe_edit(
            callback.message,
            "🧪 <b>Тестовый платёж</b>\n\n"
            "Для проверки нужен кошелёк: платить вы будете сами себе, на свой "
            "адрес. Добавьте кошелёк и вернитесь сюда.",
            keyboards.back_to_menu(),
        )
        return

    # Кошелёк может быть единственным, а может выбираться мерчантом
    # (см. `choose_demo_wallet`). Выдача счёта — одна на оба случая: копия
    # платёжной логики во второй ветке означала бы, что однажды поправят одну
    # и забудут другую, а расхождение здесь стоит денег.
    if len(wallets) > 1:
        await ui.safe_edit(
            callback.message,
            "🧪 <b>Тестовый платёж</b>\n\n"
            "В какой сети проверить? Платёж вы отправите сами себе, на свой "
            "адрес в выбранной сети.",
            keyboards.demo_wallets_menu(wallets),
        )
        await callback.answer()
        return

    await _issue_demo(session, merchant, callback, wallets[0])


async def _issue_demo(
    session: AsyncSession,
    merchant: Merchant,
    callback: CallbackQuery,
    wallet,  # noqa: ANN001
) -> None:
    """Выставить тестовый счёт на этом кошельке и показать его."""
    if callback.message is None:
        await callback.answer("Недоступно", show_alert=True)
        return
    try:
        asset = get_asset(wallet.network, wallet.asset)
    except UnknownAsset as exc:
        await callback.answer(str(exc)[: ui.ALERT_LIMIT], show_alert=True)
        return

    invoice, allocation, _created = await create_invoice(
        session,
        merchant=merchant,
        wallet=wallet,
        asset=asset,
        amount_base_raw=to_raw(DEMO_AMOUNT, asset.decimals),
        confirmations_required=1,
        ttl_seconds=DEMO_TTL_SECONDS,
        tolerance_bps=100,
    )
    # Фиксация до показа: счёт обязан существовать в базе к моменту, когда
    # мерчант увидит сумму. Иначе он заплатит по счёту, которого нет.
    await session.commit()
    await ui.safe_edit(
        callback.message,
        texts.demo_invoice_text(
            invoice, address=allocation.address, network=wallet.network.upper()
        ),
        keyboards.demo_menu(invoice_id=invoice.id),
    )
    await callback.answer()


@router.callback_query(F.data.startswith("demo:wallet:"))
async def choose_demo_wallet(
    callback: CallbackQuery, session: AsyncSession, merchant: Merchant
) -> None:
    """Тестовый платёж в выбранной мерчантом сети.

    Кошелёк ищется СРЕДИ КОШЕЛЬКОВ ЭТОГО МЕРЧАНТА. Идентификатор приходит
    из callback-данных, то есть может быть любым, и подстановка чужого
    идентификатора выдала бы счёт на чужой адрес — это была бы утечка,
    а не косметическая ошибка.
    """
    if callback.message is None or callback.data is None:
        await callback.answer("Недоступно", show_alert=True)
        return
    raw = callback.data.rsplit(":", 1)[1]
    if not raw.isdigit():
        await callback.answer("Недоступно", show_alert=True)
        return

    wallets = await list_wallets(session, merchant)
    wallet = next((item for item in wallets if item.id == int(raw)), None)
    if wallet is None:
        await callback.answer("Кошелёк не найден", show_alert=True)
        return

    await _issue_demo(session, merchant, callback, wallet)


@router.callback_query(F.data.startswith("demo:check:"))
async def check_demo(
    callback: CallbackQuery, session: AsyncSession, merchant: Merchant
) -> None:
    """Показать, что произошло с тестовым счётом.

    Читается из базы, а не из цепи: сопоставление и подтверждения — работа
    воркеров, и повторять её здесь значило бы проверять не то, что работает
    у клиента, а собственную копию логики.
    """
    invoice_id = _id_of(callback.data.rsplit(":", 1)[1])
    try:
        card = await invoice_card(session, merchant, invoice_id=invoice_id)
    except MerchantError as exc:
        await callback.answer(str(exc)[: ui.ALERT_LIMIT], show_alert=True)
        return
    if card.invoice.status is InvoiceStatus.PAID:
        await ui.safe_edit(
            callback.message,
            texts.demo_success_text(card.invoice),
            keyboards.back_to_menu(),
        )
        await callback.answer("Оплачено")
        return
    await ui.safe_edit(
        callback.message,
        texts.invoice_card_text(card),
        keyboards.demo_menu(invoice_id=invoice_id),
    )
    await callback.answer("Пока не оплачен")


@router.callback_query(F.data == "help:code")
async def show_code(callback: CallbackQuery, settings: Settings) -> None:
    """Готовый пример вызова — под копирование.

    Сниппет отдаётся целиком, без «здесь ваш код»: пример с пропусками
    заставляет угадывать формат, а угадывание — это и есть та причина,
    по которой интеграция не доходит до первого платежа.
    """
    await ui.safe_edit(
        callback.message,
        texts.code_sample_text(base_url=settings.public_base_url),
        keyboards.back_to_menu(),
    )
    await callback.answer()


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


def _card_markup(card):  # noqa: ANN001, ANN202 — карточка счёта
    """Клавиатура карточки счёта: отмена — только у ждущего оплату.

    Признак берётся из САМОГО счёта, а не из callback-данных: состояние
    меняется само, и кнопка «отменить» у оплаченного счёта вела бы в отказ.
    """
    return keyboards.invoice_card_menu(
        invoice_id=card.invoice.id,
        cancellable=card.invoice.status is InvoiceStatus.PENDING,
    )
