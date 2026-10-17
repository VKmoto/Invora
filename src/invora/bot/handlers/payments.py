"""Платежи и счета: список, поиск по номеру, карточка счёта.

Раздел отвечает на два вопроса мерчанта, которые до него негде было задать:
«дошли ли деньги» и «что с конкретным заказом». Первый закрывается списком
зачислений, второй — карточкой счёта, которую можно переслать покупателю.

Почему отдельный модуль, а не строка в статистике: список счетов и статистика
живут по разным правилам. Статистика — сводка, её смотрят редко; счета смотрят
после каждой жалобы клиента, и им нужны поиск, листание и переход к деталям.
"""

from __future__ import annotations

from decimal import Decimal, InvalidOperation

from aiogram import F, Router
from aiogram.filters import StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message
from sqlalchemy.ext.asyncio import AsyncSession

from invora.attribution.base import AttributionError
from invora.bot import keyboards, texts, ui
from invora.i18n import t
from invora.bot.states import InvoiceForm
from invora.core.assets import UnknownAsset, get_asset
from invora.core.config import Settings
from invora.core.money import MoneyError, to_raw
from invora.core.payment_links import invoice_links
from invora.db.models import InvoiceStatus, Merchant, Wallet
from invora.services.billing import BillingError
from invora.services.invoices import (
    INVOICE_SOURCE_BOT,
    INVOICE_SOURCE_BOT_TEST,
    InvoiceError,
    cancel_invoice,
    confirmations_for,
    create_invoice,
    manual_invoices_count,
)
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

#: Что сказать, если сумму не удалось разобрать. Отдельным текстом, потому
#: что это самая частая ошибка ввода, и в ней нужно назвать и формат, и предел
#: знаков после запятой — иначе человек будет перебирать варианты.
#:
#: Отдельной функцией, а не константой: текст зависит от языка, а язык
#: выбирается на каждый апдейт. Константа застыла бы на том языке, который
#: был при запуске процесса.
def bad_amount_hint() -> str:
    return t("amount.hint")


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
            t("pay.cancel_too_late"),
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
    await callback.answer(t("pay.cancelled"))


@router.callback_query(F.data == "menu:new_invoice")
async def new_invoice(
    callback: CallbackQuery,
    session: AsyncSession,
    merchant: Merchant,
    state: FSMContext,
    settings: Settings,
) -> None:
    """Выставить счёт вручную — без API и без кода на стороне мерчанта.

    ЗАЧЕМ ЭТО В БОТЕ. Пока интеграция не написана, единственный способ
    увидеть своими глазами, как работает приём в конкретной сети, — выставить
    счёт руками. Тестовый платёж для этого тоже годится, но он всегда на
    минимальную сумму и с одним подтверждением: по нему не видно ни того,
    как ведёт себя счёт на настоящую сумму, ни того, что увидит покупатель.

    ПОЧЕМУ СЧЕТОВ ДЕСЯТЬ. Счёт из меню — инструмент знакомства, а не замена
    API: без ограничения бот стал бы бесплатным генератором счетов в обход
    интеграции, и по журналу нельзя было бы понять, пользуются API или
    щёлкают кнопки. Предел задаётся настройкой, чтобы владелец сервиса мог
    его поднять, не трогая код.
    """
    if callback.message is None:
        await callback.answer(t("alert.unavailable"), show_alert=True)
        return
    limit = settings.manual_invoice_limit
    left = await _manual_invoices_left(session, merchant, settings)
    if left <= 0 and limit > 0:
        await ui.safe_edit(
            callback.message,
            texts.manual_invoices_exhausted_text(limit=limit),
            keyboards.back_to_menu(),
        )
        await callback.answer()
        return
    wallets = await list_wallets(session, merchant)
    if not wallets:
        await ui.safe_edit(
            callback.message,
            t("new_invoice.no_wallets"),
            keyboards.wallets_menu([]),
        )
        await callback.answer()
        return
    if len(wallets) > 1:
        await ui.safe_edit(
            callback.message,
            t("new_invoice.choose_network"),
            keyboards.invoice_wallets_menu(wallets),
        )
        await callback.answer()
        return
    await _ask_amount(callback, state, wallets[0], left=left)


@router.callback_query(F.data.startswith("inv:net:"))
async def choose_invoice_wallet(
    callback: CallbackQuery,
    session: AsyncSession,
    merchant: Merchant,
    state: FSMContext,
    settings: Settings,
) -> None:
    """Кошелёк для счёта: идентификатор ищется среди СВОИХ кошельков.

    Данные кнопки приходят извне и могут быть любыми: подстановка чужого
    идентификатора выставила бы счёт на чужой адрес.
    """
    if callback.data is None:
        await callback.answer(t("alert.unavailable"), show_alert=True)
        return
    wallet = await _own_wallet(session, merchant, callback.data.rsplit(":", 1)[1])
    if wallet is None:
        await callback.answer(t("alert.wallet_not_found"), show_alert=True)
        return
    # Предел проверяется и здесь: между открытием экрана и нажатием кнопки
    # мерчант мог израсходовать остаток в другом окне.
    left = await _manual_invoices_left(session, merchant, settings)
    if left <= 0 and settings.manual_invoice_limit > 0:
        await callback.answer(
            t("manual.exhausted_short"), show_alert=True
        )
        return
    await _ask_amount(callback, state, wallet, left=left)


async def _manual_invoices_left(
    session: AsyncSession, merchant: Merchant, settings: Settings
) -> int:
    """Сколько ручных счетов осталось. Ноль в настройке — без ограничения.

    Возвращается большое число вместо минуса: вызывающему важно «хватает ли»,
    и отрицательный остаток превращался бы в отдельную ветку проверок.
    """
    if settings.manual_invoice_limit <= 0:
        return 10**9
    used = await manual_invoices_count(session, merchant.id)
    return max(0, settings.manual_invoice_limit - used)


async def _ask_amount(
    callback: CallbackQuery, state: FSMContext, wallet: Wallet, *, left: int
) -> None:
    """Спросить сумму и запомнить выбранный кошелёк в состоянии диалога."""
    await state.set_state(InvoiceForm.amount)
    await state.update_data(invoice_wallet_id=wallet.id)
    if callback.message is not None:
        await ui.safe_edit(
            callback.message,
            texts.new_invoice_amount_text(wallet, left=left),
            keyboards.cancel_only(),
        )
    await callback.answer()


@router.message(StateFilter(InvoiceForm.amount), F.text, ~F.text.startswith("/"))
async def create_manual_invoice(
    message: Message,
    state: FSMContext,
    session: AsyncSession,
    merchant: Merchant,
    settings: Settings,
) -> None:
    """Создать счёт на присланную сумму и показать обычную карточку счёта.

    Счёт НАСТОЯЩИЙ: он идёт тем же путём, что счёт из API, — сопоставление,
    подтверждения, вебхук. Именно поэтому он годится для проверки сети:
    мерчант видит не макет, а то же, что увидит его покупатель.
    """
    await ui.drop_incoming(message)
    data = await state.get_data()
    wallet = await _own_wallet(session, merchant, data.get("invoice_wallet_id"))
    if wallet is None:
        await state.clear()
        await ui.finish_scenario(
            message,
            t("alert.wallet_gone"),
            reply_markup=keyboards.back_to_menu(),
        )
        return
    try:
        asset = get_asset(wallet.network, wallet.asset)
    except UnknownAsset as exc:
        await state.clear()
        await ui.finish_scenario(
            message,
            f"⚠️ {texts.esc(str(exc))}",
            reply_markup=keyboards.back_to_menu(),
        )
        return

    amount_raw = _amount_to_raw(message.text or "", asset)
    if amount_raw is None:
        # Состояние НЕ сбрасываем: сумму легко перепутать или прислать
        # с лишними знаками, и начинать из-за опечатки заново незачем.
        await ui.say(message, bad_amount_hint(), reply_markup=keyboards.cancel_only())
        return

    # Предел проверяется ЕЩЁ РАЗ, прямо перед созданием: между вопросом о сумме
    # и ответом мог пройти не один час, а состояние в базе за это время
    # изменилось. Проверка «на входе» без этой была бы украшением.
    if settings.manual_invoice_limit > 0:
        used = await manual_invoices_count(session, merchant.id)
        if used >= settings.manual_invoice_limit:
            await state.clear()
            await ui.finish_scenario(
                message,
                texts.manual_invoices_exhausted_text(
                    limit=settings.manual_invoice_limit
                ),
                reply_markup=keyboards.back_to_menu(),
            )
            return

    try:
        invoice, _allocation, _created = await create_invoice(
            session,
            merchant=merchant,
            wallet=wallet,
            asset=asset,
            amount_base_raw=amount_raw,
            # Та же глубина подтверждений, что у счёта из API: иначе проверка
            # показывала бы не то, что будет у клиента.
            confirmations_required=confirmations_for(settings, asset),
            ttl_seconds=settings.invoice_ttl_seconds,
            tolerance_bps=settings.default_tolerance_bps,
            source=INVOICE_SOURCE_BOT,
        )
    except (BillingError, AttributionError) as exc:
        # Тарифный отказ или исчерпанная ёмкость сумм — не поломка: мерчант
        # должен увидеть причину, а не пустой экран. Сценарий на этом кончился,
        # поэтому приглашение убираем вместе с ним.
        await state.clear()
        await ui.finish_scenario(
            message,
            f"⛔️ {texts.esc(str(exc))}",
            reply_markup=keyboards.back_to_menu(),
        )
        return

    await state.clear()
    # Фиксация до ответа: показывать счёт, которого нет в базе, нельзя —
    # мерчант заплатит по нему и не найдёт. Приглашение ввести сумму было
    # экраном, поэтому убирается: `finish_scenario`.
    await session.commit()
    card = await invoice_card(session, merchant, invoice_id=invoice.id)
    await ui.finish_scenario(
        message, texts.invoice_card_text(card), reply_markup=_card_markup(card)
    )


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
            t("pay.find_prompt"),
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
            texts.error_text(str(exc)) + t("pay.find_retry"),
            reply_markup=keyboards.cancel_only(),
        )
        return
    await state.clear()
    # Приглашение «пришлите номер» было экраном: `finish_scenario` убирает
    # его и показывает карточку счёта. Иначе приглашение висело бы рядом
    # с найденным счётом — и предлагало то, что уже сделано.
    await ui.finish_scenario(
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
        await callback.answer(t("alert.unavailable"), show_alert=True)
        return
    wallets = await list_wallets(session, merchant)
    if not wallets:
        await callback.answer(t("alert.wallet_needed"), show_alert=True)
        await ui.safe_edit(
            callback.message,
            t("demo.need_wallet"),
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
            t("demo.choose_network"),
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
        await callback.answer(t("alert.unavailable"), show_alert=True)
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
        source=INVOICE_SOURCE_BOT_TEST,
    )
    # Фиксация до показа: счёт обязан существовать в базе к моменту, когда
    # мерчант увидит сумму. Иначе он заплатит по счёту, которого нет.
    await session.commit()
    # Ссылки на кошельки: тестовый платёж — такое же место, где мы принимаем
    # крипту, и вводить адрес с суммой руками здесь так же незачем.
    links = invoice_links(
        network=wallet.network,
        asset_symbol=invoice.asset,
        address=allocation.address,
        amount_raw=invoice.amount_raw,
        decimals=invoice.decimals,
    )
    await ui.safe_edit(
        callback.message,
        texts.demo_invoice_text(
            invoice,
            address=allocation.address,
            network=wallet.network.upper(),
            links=links,
        ),
        keyboards.demo_menu(invoice_id=invoice.id, links=links),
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
        await callback.answer(t("alert.unavailable"), show_alert=True)
        return
    raw = callback.data.rsplit(":", 1)[1]
    if not raw.isdigit():
        await callback.answer(t("alert.unavailable"), show_alert=True)
        return

    wallets = await list_wallets(session, merchant)
    wallet = next((item for item in wallets if item.id == int(raw)), None)
    if wallet is None:
        await callback.answer(t("alert.wallet_not_found"), show_alert=True)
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
        await callback.answer(t("demo.paid"))
        return
    await ui.safe_edit(
        callback.message,
        texts.invoice_card_text(card),
        keyboards.demo_menu(invoice_id=invoice_id),
    )
    await callback.answer(t("demo.not_paid"))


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


async def _own_wallet(session: AsyncSession, merchant: Merchant, raw_id: object) -> Wallet | None:
    """Кошелёк мерчанта по идентификатору из callback-данных или состояния.

    Идентификатор приходит извне, поэтому ищется СРЕДИ СВОИХ: подстановка
    чужого выставила бы счёт на адрес, которого мерчант не контролирует.
    """
    try:
        wallet_id = int(raw_id)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None
    wallets = await list_wallets(session, merchant)
    return next((item for item in wallets if item.id == wallet_id), None)


def _amount_to_raw(text: str, asset) -> int | None:  # noqa: ANN001 — Asset из core.money
    """Сумма из сообщения в младшие единицы. None — разобрать не удалось.

    Запятая принимается как десятичный разделитель: по-русски пишут «0,5»,
    и отказ из-за неё выглядел бы поломкой бота. Пробелы внутри числа
    убираются по той же причине («1 000» — это тысяча, а не ошибка).
    """
    cleaned = text.strip().replace(",", ".").replace(" ", "").replace("\u00a0", "")
    if not cleaned:
        return None
    try:
        raw = to_raw(Decimal(cleaned), asset.decimals)
    except (InvalidOperation, MoneyError, ValueError):
        return None
    # Ноль и отрицательное — не сумма: счёт на них выставить нечем.
    return raw if raw > 0 else None
