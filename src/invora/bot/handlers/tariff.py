"""Тариф и баланс: покупка пакетов криптой и звёздами.

Раздел отвечает на вопрос «сколько это стоит и как заплатить» — раньше ответа
не было нигде: пакеты начислялись вручную из админ-пульта, а мерчант не видел
ни тарифа, ни цены, ни баланса.

ДВЕ ОПЛАТЫ, ДВА РАЗНЫХ МЕХАНИЗМА, и это не дублирование:
  * крипта приходит НА НАШ адрес обычным переводом, и опознаётся тем же
    сопоставлением, что и платежи клиентов. Счёт выставляется на служебного
    мерчанта, покупатель зашит в ключ идемпотентности;
  * звёзды приходят от Telegram, а не из цепи: их не с чем сопоставлять,
    и подтверждение приходит готовым. Защита от повтора — блокировка строки
    мерчанта и метка платежа в описании движения.

НИ ОДНА ИЗ ДВУХ НЕ НАЧИСЛЯЕТ ПАКЕТ ДВАЖДЫ, и обе проверяются тестами
на повторное нажатие и на повторную доставку события.
"""

from __future__ import annotations

import logging

from aiogram import F, Router
from aiogram.exceptions import TelegramAPIError
from aiogram.types import CallbackQuery, LabeledPrice, Message, PreCheckoutQuery
from sqlalchemy.ext.asyncio import AsyncSession

from invora.bot import keyboards, texts, ui
from invora.core.config import Settings
from invora.core.go_links import redirect_buttons
from invora.core.payment_links import invoice_links
from invora.core.tariffs import CURRENCY, find_package, format_price, packages
from invora.db.models import Merchant
from invora.i18n import package_title, t
from invora.services import billing
from invora.services.billing import AlreadyGrantedError, BillingError
from invora.services.vault import sync_service_wallets

logger = logging.getLogger(__name__)

router = Router(name="tariff")


def _stars_available(settings: Settings) -> bool:
    """Можно ли продавать за звёзды.

    Только если у нас есть свой бот: счёт на звёзды выставляет он, и без
    токена кнопка вела бы в ошибку.
    """
    return bool(settings.telegram_bot_token)


def _crypto_networks(wallets) -> list[str]:  # noqa: ANN001 — кошельки приёма
    """В каких сетях можно принять оплату пакета.

    Источник — наши адреса приёма из пульта («Наши адреса»), а не переменная
    окружения: два списка расходятся, и счёт выставлялся бы на адрес, которого
    владелец не ждёт.
    """
    return [wallet.network for wallet in wallets]


#: Пределы Telegram для счёта. Нарушение любого из них — отказ в ответ
#: на вызов, поэтому проверяем сами: своя проверка называет поле, а чужой
#: отказ приходит одной строкой, по которой неясно, что чинить.
STARS_TITLE_LIMIT = 32
STARS_DESCRIPTION_LIMIT = 255
STARS_PAYLOAD_LIMIT = 128


def stars_invoice_problem(package, *, title: str, description: str, payload: str) -> str | None:  # noqa: ANN001, E501
    """Что не так со счётом ДО отправки. None — всё в порядке.

    Проверка появилась после живой попытки оплаты звёздами: счёт не ушёл,
    а в чате было «внутренняя ошибка». Оказалось, что параметры у нас верные
    (заголовок, описание и payload проверены), и виновата настройка бота —
    но разбираться пришлось по коду и документации. Если однажды неверным
    окажется поле, эта проверка скажет о нём прямо.
    """
    if not title or len(title) > STARS_TITLE_LIMIT:
        return t("stars.problem_title", length=len(title), limit=STARS_TITLE_LIMIT)
    if not description or len(description) > STARS_DESCRIPTION_LIMIT:
        return t(
            "stars.problem_description",
            length=len(description),
            limit=STARS_DESCRIPTION_LIMIT,
        )
    if not payload or len(payload.encode("utf-8")) > STARS_PAYLOAD_LIMIT:
        return t(
            "stars.problem_payload",
            length=len(payload.encode("utf-8")),
            limit=STARS_PAYLOAD_LIMIT,
        )
    if not package.stars:
        return t("stars.problem_no_stars")
    return None


def telegram_reason(error: Exception) -> str:
    """Текст отказа Telegram без служебной обвязки.

    aiogram приписывает своё: «Telegram server says - Bad Request: ...».
    В сообщении владельцу нужна причина, а не название библиотеки.
    """
    text = str(error).strip()
    for prefix in ("Telegram server says - ", "Telegram server says: "):
        if text.startswith(prefix):
            text = text[len(prefix) :]
    return text[:300]


@router.callback_query(F.data == "menu:tariff")
async def show_tariff(
    callback: CallbackQuery,
    session: AsyncSession,
    merchant: Merchant,
    settings: Settings,
) -> None:
    state = await billing.quota_state(session, merchant)
    movements = await billing.ledger_movements(session, merchant.id)
    # Каталог считается от настроенной цены за счёт, поэтому берётся один раз
    # на экран: показанные цены и цены в кнопках обязаны совпадать.
    catalog = packages()
    # Сверка перед чтением: наши адреса могли быть добавлены в пульт раньше,
    # чем появилась связь «наш адрес = адрес приёма оплаты за пакеты».
    await sync_service_wallets(session)
    networks = _crypto_networks(await billing.service_wallets(session))
    if callback.message is not None:
        await ui.safe_edit(
            callback.message,
            texts.tariff_screen(state, movements, packages=catalog),
            keyboards.tariff_menu(
                packages=catalog,
                can_pay_crypto=bool(networks),
                can_pay_stars=_stars_available(settings),
            ),
        )
    await callback.answer()


@router.callback_query(F.data.startswith("tariff:pay:crypto:"))
async def pay_crypto(
    callback: CallbackQuery,
    session: AsyncSession,
    merchant: Merchant,
    settings: Settings,
) -> None:
    """Выставить счёт на оплату пакета криптой.

    Если наши адреса есть в нескольких сетях, сначала спрашиваем сеть: счёт
    выставляется в одной, и выбирать её за покупателя — значит однажды
    выставить счёт в сети, которой у него нет.
    """
    package = find_package(callback.data.rsplit(":", 1)[1])
    if package is None:
        await callback.answer(t("alert.package_gone"), show_alert=True)
        return
    networks = _crypto_networks(await billing.service_wallets(session))
    if not networks:
        await callback.answer(
            t("alert.crypto_not_configured"),
            show_alert=True,
        )
        return
    if len(networks) > 1:
        if callback.message is not None:
            await ui.safe_edit(
                callback.message,
                texts.topup_network_ask_text(package),
                keyboards.tariff_networks(package_id=package.id, networks=networks),
            )
        await callback.answer()
        return
    await _issue_topup(
        callback, session, merchant, package, network=networks[0], settings=settings
    )


@router.callback_query(F.data.startswith("tariff:net:"))
async def pay_crypto_in_network(
    callback: CallbackQuery,
    session: AsyncSession,
    merchant: Merchant,
    settings: Settings,
) -> None:
    """Сеть выбрана: выставляем счёт в ней."""
    parts = callback.data.split(":")
    if len(parts) != 4:
        await callback.answer(t("alert.bad_action"))
        return
    package = find_package(parts[2])
    network = parts[3].strip().lower()
    if package is None:
        await callback.answer(t("alert.package_gone"), show_alert=True)
        return
    if network not in _crypto_networks(await billing.service_wallets(session)):
        # Проверка не формальность: данные кнопки приходят извне, и счёт
        # в сети без нашего адреса выставить нечем.
        await callback.answer(t("alert.network_not_configured"), show_alert=True)
        return
    await _issue_topup(
        callback, session, merchant, package, network=network, settings=settings
    )


async def _issue_topup(
    callback: CallbackQuery,
    session: AsyncSession,
    merchant: Merchant,
    package,  # noqa: ANN001 — Package из core.tariffs
    *,
    network: str,
    settings: Settings,
) -> None:
    """Выставить счёт и показать его. Общий путь для одной и нескольких сетей."""
    try:
        invoice, _created = await billing.create_topup_invoice(
            session, merchant, package, network=network
        )
    except BillingError as exc:
        await callback.answer(str(exc)[: ui.ALERT_LIMIT], show_alert=True)
        return
    # Фиксация до ответа: иначе счёт показан, а в базе его нет.
    await session.commit()
    # Адрес и ссылки: счёт без адреса заплатить нельзя, а ссылки без адреса
    # не построить. Кошелёк берётся тот же, на который выставлен счёт.
    wallet = await billing.service_wallet(session, network)
    address = wallet.address_norm if wallet is not None else ""
    links = invoice_links(
        network=network,
        asset_symbol=invoice.asset,
        address=address,
        amount_raw=invoice.amount_raw,
        decimals=invoice.decimals,
    )
    if callback.message is not None:
        await ui.safe_edit(
            callback.message,
            texts.topup_invoice_text(
                invoice, package, network=network, address=address, links=links
            ),
            keyboards.topup_menu(
                package_id=package.id,
                links=links,
                # Схемы (ethereum:, trust://, solana:, ton://) становятся
                # кнопками через наш редирект: сама схема кнопкой не ставится.
                extra=redirect_buttons(
                    links,
                    base_url=settings.public_base_url,
                    secret=settings.secret_key,
                ),
            ),
        )
    await callback.answer()


@router.callback_query(F.data.startswith("tariff:check:"))
async def check_crypto(
    callback: CallbackQuery, session: AsyncSession, merchant: Merchant
) -> None:
    """Проверить оплату и начислить пакет.

    Проверка по кнопке, а не «само придёт»: обещать автоматику, которой нет,
    хуже, чем дать кнопку. Сопоставление платежа к этому моменту уже сделано
    матчером — здесь мы только смотрим, закрылся ли счёт.
    """
    package = find_package(callback.data.rsplit(":", 1)[1])
    if package is None:
        await callback.answer(t("alert.package_gone"), show_alert=True)
        return
    try:
        await billing.confirm_topup(session, merchant, package)
    except BillingError as exc:
        # Платёж мог ещё не дойти до нужного числа подтверждений: это не
        # ошибка мерчанта, и пугать его нечем.
        await callback.answer(str(exc)[: ui.ALERT_LIMIT])
        return
    balance = await billing.balance_minor(session, merchant.id)
    await session.commit()
    await callback.answer(t("tariff.credited"))
    if callback.message is not None:
        await ui.say(
            callback.message,
            texts.package_granted_text(package, balance_minor=balance),
            reply_markup=keyboards.back_to_menu(),
        )


@router.callback_query(F.data.startswith("tariff:pay:stars:"))
async def pay_stars(
    callback: CallbackQuery, merchant: Merchant, settings: Settings
) -> None:
    """Выставить счёт на звёзды Telegram.

    `payload` несёт и пакет, и покупателя: в `successful_payment` вернётся
    ровно он, и по нему мы поймём, кому и что начислить. Без покупателя
    в payload платёж было бы некому зачислить.
    """
    package = find_package(callback.data.rsplit(":", 1)[1])
    if package is None or not package.stars:
        await callback.answer(t("alert.stars_package_absent"), show_alert=True)
        return
    if callback.message is None or callback.bot is None:
        await callback.answer(t("alert.unavailable"), show_alert=True)
        return
    if not _stars_available(settings):
        await callback.answer(t("alert.stars_not_configured"), show_alert=True)
        return
    title = t("stars.invoice_title", title=package_title(package.id, package.title))
    description = t(
        "stars.invoice_description",
        invoices=package.invoices,
        price=format_price(package.price_minor),
        currency=CURRENCY,
    )
    payload = f"pkg:{package.id}:{merchant.id}"
    problem = stars_invoice_problem(
        package, title=title, description=description, payload=payload
    )
    if problem is not None:
        logger.error("счёт на звёзды не выставлен: %s", problem)
        await callback.answer(
            t("stars.invalid_alert", problem=problem)[: ui.ALERT_LIMIT],
            show_alert=True,
        )
        return
    try:
        await callback.bot.send_invoice(
            # Адрес чата лежит в `message.chat.id`: у сообщения НЕТ поля
            # `chat_id` — на этом падал именно этот обработчик. Ошибка жила
            # с самого появления звёзд и нашлась только на живой оплате,
            # потому что заглушка сообщения в тестах была добрее реального
            # объекта и отдавала `chat_id`.
            chat_id=callback.message.chat.id,
            title=title,
            description=description,
            payload=payload,
            currency="XTR",
            prices=[LabeledPrice(label=package.title, amount=package.stars)],
        )
    except TelegramAPIError as exc:
        # ОТКАЗ ЗДЕСЬ — ПРО НАСТРОЙКУ БОТА, А НЕ ПРО СБОЙ СЕРВИСА. Счёт
        # выставляет сам Telegram, и чаще всего причина в том, что у бота
        # не включены платежи. Показать причину нужно ПРЯМО В ЧАТЕ: владелец
        # читает чат, а не журнал хостинга, и «внутренняя ошибка» не говорит
        # ему ничего. Именно так этот случай и разбирался вручную.
        reason = telegram_reason(exc)
        logger.error("Telegram отклонил счёт на звёзды: %s", reason)
        await callback.answer(
            t("stars.rejected_alert", reason=reason)[: ui.ALERT_LIMIT],
            show_alert=True,
        )
        if callback.message is not None:
            await ui.say(
                callback.message,
                texts.stars_rejected_text(reason),
                reply_markup=keyboards.back_to_menu(),
            )
        return
    await callback.answer()


@router.pre_checkout_query()
async def pre_checkout(query: PreCheckoutQuery, settings: Settings) -> None:
    """Подтвердить готовность принять платёж.

    Telegram требует ответить в течение десяти секунд и отклоняет платёж при
    молчании. Проверяем только то, что пакет ещё существует: цену мы задали
    сами, а `payload` вернётся неизменным.
    """
    payload = query.invoice_payload or ""
    parts = payload.split(":")
    if len(parts) != 3 or parts[0] != "pkg" or find_package(parts[1]) is None:
        await query.answer(ok=False, error_message=t("alert.unknown_package"))
        return
    await query.answer(ok=True)


@router.message(F.successful_payment)
async def stars_paid(
    message: Message, session: AsyncSession, merchant: Merchant
) -> None:
    """Начислить пакет, оплаченный звёздами.

    Начисление идёт по `payload` из платежа, а не по состоянию диалога:
    платёж мог прийти через час после того, как мерчант ушёл с этого экрана.
    """
    payment = message.successful_payment
    if payment is None:
        return
    parts = (payment.invoice_payload or "").split(":")
    if len(parts) != 3 or parts[0] != "pkg":
        logger.warning("платёж звёздами с непонятным payload: %r", payment.invoice_payload)
        return
    package = find_package(parts[1])
    if package is None:
        logger.warning("оплачен исчезнувший пакет %r", parts[1])
        return
    try:
        owner_id = int(parts[2])
    except ValueError:
        return
    if owner_id != merchant.id:
        # Платил другой мерчант: начислять себе чужой платёж нельзя.
        logger.warning(
            "платёж звёздами от мерчанта %s предназначен %s", merchant.id, owner_id
        )
        return

    try:
        await billing.grant_by_stars(
            session,
            merchant,
            package,
            charge_id=payment.telegram_payment_charge_id,
            # Цена проверяется по факту оплаты, а не по payload: payload
            # приходит от клиента, а total_amount — от Telegram.
            paid_stars=payment.total_amount,
            currency=payment.currency,
        )
    except AlreadyGrantedError as exc:
        # Повторная доставка того же платежа — обычное дело, и молчать о ней
        # можно. Отличается по ТИПУ, а не по тексту сообщения: текст можно
        # поменять, и тогда повтор выглядел бы как отказ.
        logger.info(
            "платёж звёздами %s: %s", payment.telegram_payment_charge_id, exc
        )
    except BillingError as exc:
        # Всё остальное молчать не должно: если платёж не совпал по сумме или
        # уже зачтён другому мерчанту, человек обязан это узнать — иначе он
        # заплатил и не получил ничего, а следов не осталось.
        logger.warning(
            "платёж звёздами %s не зачтён (мерчант %s): %s",
            payment.telegram_payment_charge_id,
            merchant.id,
            exc,
        )
        await ui.say(
            message,
            t(
                "stars.not_credited",
                reason=texts.esc(str(exc)),
                charge=texts.esc(payment.telegram_payment_charge_id),
            ),
            reply_markup=keyboards.back_to_menu(),
        )
        await session.commit()
        return
    balance = await billing.balance_minor(session, merchant.id)
    await session.commit()
    await ui.say(
        message,
        texts.package_granted_text(package, balance_minor=balance),
        reply_markup=keyboards.back_to_menu(),
    )
