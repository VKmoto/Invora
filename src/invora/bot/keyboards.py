"""Инлайн-клавиатуры бота.

Схема callback-данных: `<раздел>:<действие>[:<аргумент>]`. Плоские строки
вместо вложенных структур — их видно в логах и легко фильтровать.

ПОДПИСИ КНОПОК ЖИВУТ В КАТАЛОГАХ (`i18n`). Здесь только состав
клавиатуры и порядок кнопок: язык меняется подписью, а не устройством меню.
Названия пакетов тоже берутся из каталога — «Старт» и «Start» это текст
интерфейса, а не расчёт.
"""

from __future__ import annotations

from collections.abc import Sequence

from aiogram.types import InlineKeyboardMarkup
from aiogram.utils.keyboard import InlineKeyboardBuilder

from invora.i18n import package_title, t
from invora.core.assets import assets_for_network
from invora.db.models import (
    ApiKey,
    Merchant,
    UnmatchedTransfer,
    Wallet,
    WebhookDelivery,
)


def main_menu(*, admin: bool = False) -> InlineKeyboardMarkup:
    """Меню продавца. Кнопка пульта видна ТОЛЬКО владельцу сервиса.

    Пульт был доступен единственным способом — командой `/admin`, и это плохо
    не только тем, что о нём надо помнить. Хуже другое: у владельца не было
    никакого способа убедиться, что бот его узнал. Он набирал команду, не
    получал ответа (посторонним пульт не отвечает молча, иначе «нельзя» само
    сообщает, что дверь есть) и делал вывод, что пульт не работает.

    Кнопка решает оба: владелец видит вход, а её отсутствие сразу означает,
    что бот не считает его владельцем — то есть дело в списке ID, а не
    в пульте. Постороннему она не показывается, поэтому правило молчания
    не нарушено.
    """
    builder = InlineKeyboardBuilder()
    builder.button(text=t("btn.stats"), callback_data="menu:stats")
    builder.button(text=t("btn.payments"), callback_data="menu:payments")
    builder.button(text=t("btn.new_invoice"), callback_data="menu:new_invoice")
    builder.button(text=t("btn.wallets"), callback_data="menu:wallets")
    builder.button(text=t("btn.keys"), callback_data="menu:keys")
    builder.button(text=t("btn.webhook"), callback_data="menu:webhook")
    builder.button(text=t("btn.unmatched"), callback_data="menu:unmatched")
    builder.button(text=t("btn.tariff"), callback_data="menu:tariff")
    builder.button(text=t("btn.demo"), callback_data="menu:demo")
    builder.button(text=t("btn.help"), callback_data="menu:help")
    builder.button(text=t("btn.support"), callback_data="menu:support")
    if admin:
        builder.button(text=t("btn.admin"), callback_data="admin:main")
        builder.adjust(2, 2, 2, 2, 1, 1)
    else:
        builder.adjust(2, 2, 2, 2, 1)
    return builder.as_markup()


def invoice_wallets_menu(wallets) -> InlineKeyboardMarkup:  # noqa: ANN001
    """Выбор кошелька для счёта, выставленного вручную.

    Нужен, когда кошельков несколько: счёт выставляется на конкретный адрес,
    и «взять первый» значит однажды выставить счёт не в той сети. Сеть и актив
    стоят в подписи — выбор видно до нажатия, а не после.
    """
    builder = InlineKeyboardBuilder()
    for wallet in wallets:
        builder.button(
            text=t(
                "btn.wallet_choice",
                network=wallet.network.upper(),
                asset=wallet.asset,
            ),
            callback_data=f"inv:net:{wallet.id}",
        )
    builder.button(text=t("btn.menu"), callback_data="menu:main")
    builder.adjust(1)
    return builder.as_markup()


def help_menu() -> InlineKeyboardMarkup:
    """Помощь: пример кода рядом с объяснением, а не в другом разделе."""
    builder = InlineKeyboardBuilder()
    builder.button(text=t("btn.code_sample"), callback_data="help:code")
    builder.button(text=t("btn.menu"), callback_data="menu:main")
    builder.adjust(1)
    return builder.as_markup()


def demo_wallets_menu(wallets) -> InlineKeyboardMarkup:  # noqa: ANN001
    """Выбор сети для тестового платежа.

    Нужен, когда кошельков больше одного. Без него тест брал первый
    добавленный кошелёк, и мерчант, желавший проверить TON, платил в Tron,
    не понимая, где именно идёт проверка. Сеть в подписи кнопки — чтобы
    выбранная сеть была видна до нажатия, а не после.
    """
    builder = InlineKeyboardBuilder()
    for wallet in wallets:
        builder.button(
            text=t(
                "btn.demo_network",
                network=wallet.network.upper(),
                asset=wallet.asset,
            ),
            callback_data=f"demo:wallet:{wallet.id}",
        )
    builder.button(text=t("btn.menu"), callback_data="menu:main")
    builder.adjust(1)
    return builder.as_markup()


def demo_menu(*, invoice_id: int, links=(), extra=()) -> InlineKeyboardMarkup:  # noqa: ANN001, ANN003
    """Кнопки тестового платежа: ссылки кошельков и проверка.

    Ссылки идут кнопкой, если это https-ссылка кошелька; сxeмы
    (`ethereum:`, `solana:`) уходят текстом сообщения — см.
    `texts.wallet_links_text`.
    """
    from invora.core.payment_links import button_links, wallet_title

    builder = InlineKeyboardBuilder()
    for link in button_links(list(links)):
        builder.button(
            text=t("btn.wallet_open", wallet=wallet_title(link.wallet)), url=link.url
        )
    # Схемы (`ethereum:`, `solana:`, `ton://`, `trust://`) — через наш редирект:
    # сама схема кнопкой не ставится, а https-адрес редиректа ставится и уводит
    # в кошелёк (см. `core.go_links`).
    for title, url in extra:
        builder.button(text=t("btn.wallet_redirect", wallet=title), url=url)
    builder.button(
        text=t("btn.check"), callback_data=f"demo:check:{invoice_id}"
    )
    builder.button(text=t("btn.menu"), callback_data="menu:main")
    builder.adjust(1)
    return builder.as_markup()


def tariff_menu(
    *, packages, can_pay_crypto: bool, can_pay_stars: bool
) -> InlineKeyboardMarkup:
    """Кнопки покупки пакетов.

    Способ оплаты показывается только тот, который действительно доступен:
    кнопка «оплатить криптой» при незаданных наших адресах вела бы в отказ,
    а это хуже, чем её отсутствие.
    """
    builder = InlineKeyboardBuilder()
    for package in packages:
        title = package_title(package.id, package.title)
        if can_pay_crypto:
            builder.button(
                text=t(
                    "btn.crypto",
                    title=title,
                    invoices=package.invoices,
                ),
                callback_data=f"tariff:pay:crypto:{package.id}",
            )
        if can_pay_stars and package.stars:
            builder.button(
                text=t(
                    "btn.stars",
                    title=title,
                    invoices=package.invoices,
                    stars=package.stars,
                ),
                callback_data=f"tariff:pay:stars:{package.id}",
            )
    builder.adjust(1)
    builder.button(text=t("btn.menu"), callback_data="menu:main")
    return builder.as_markup()


def tariff_networks(*, package_id: str, networks: Sequence[str]) -> InlineKeyboardMarkup:
    """Выбор сети для оплаты пакета криптой.

    Кнопка на каждую сеть, где у владельца сервиса есть адрес приёма. Сеть
    в подписи — чтобы выбор был виден до нажатия, а не после.
    """
    builder = InlineKeyboardBuilder()
    for network in networks:
        builder.button(
            text=network.upper(), callback_data=f"tariff:net:{package_id}:{network}"
        )
    builder.button(text=t("btn.menu"), callback_data="menu:main")
    builder.adjust(1)
    return builder.as_markup()


def topup_menu(*, package_id: str, links=(), extra=()) -> InlineKeyboardMarkup:  # noqa: ANN001, ANN003
    """Кнопки счёта на оплату пакета.

    Кроме «я оплатил» здесь ссылки на кошельки — те, что помещаются в кнопку,
    то есть https-ссылки кошельков (Trust Wallet, Tonkeeper). Схемы
    (`ethereum:`, `solana:`) в кнопку Telegram не влезают и уходят текстом
    сообщения: см. `texts.wallet_links_text`.
    """
    builder = InlineKeyboardBuilder()
    from invora.core.payment_links import button_links, wallet_title

    for link in button_links(list(links)):
        builder.button(
            text=t("btn.wallet_open", wallet=wallet_title(link.wallet)), url=link.url
        )
    for title, url in extra:
        builder.button(text=t("btn.wallet_redirect", wallet=title), url=url)
    builder.button(
        text=t("btn.i_paid"), callback_data=f"tariff:check:{package_id}"
    )
    builder.button(text=t("btn.menu"), callback_data="menu:main")
    builder.adjust(1)
    return builder.as_markup()


def payments_menu(
    rows: list, *, page: int, pages: int, has_transfers: bool = False
) -> InlineKeyboardMarkup:
    """Список платежей: кнопка на счёт, листание и поиск.

    Кнопка ведёт в карточку СЧЁТА, а не показывает перевод отдельно: вопрос
    мерчанта звучит «что с этим заказом», и ответ на него — состояние счёта.
    """
    builder = InlineKeyboardBuilder()
    for invoice, transfer in rows:
        status = getattr(transfer.status, "value", "")
        mark = {"confirmed": "✅", "reorged": "⚠️"}.get(status, "⏳")
        builder.button(
            text=f"{mark} {invoice.public_id} · {invoice.asset}",
            callback_data=f"pay:card:{invoice.id}",
        )
    builder.adjust(1)

    navigation = InlineKeyboardBuilder()
    if page > 0:
        navigation.button(text="◀️", callback_data=f"pay:list:{page - 1}")
    if page + 1 < pages:
        navigation.button(text="▶️", callback_data=f"pay:list:{page + 1}")
    if page > 0 or page + 1 < pages:
        navigation.adjust(2)
    navigation.button(text=t("btn.find_invoice"), callback_data="pay:find")
    navigation.button(text=t("btn.menu"), callback_data="menu:main")
    builder.attach(navigation)
    return builder.as_markup()


def invoice_card_menu(
    *, invoice_id: int, cancellable: bool = False
) -> InlineKeyboardMarkup:
    """Кнопки карточки счёта.

    «Обновить» обновляет ИМЕННО карточку: состояние счёта меняется само
    (пришёл платёж, набрались подтверждения), и самая частая причина нажать
    кнопку — узнать, не изменилось ли что-то здесь. Кнопка, которая уводила бы
    при этом в список, заставляла бы возвращаться обратно.

    «Отменить» показывается только у счёта, который ещё ждёт оплату: у счёта
    с пришедшими деньгами отмена разорвала бы связь с платежом, и кнопка,
    ведущая в отказ, хуже её отсутствия.
    """
    builder = InlineKeyboardBuilder()
    builder.button(text=t("btn.refresh"), callback_data=f"pay:card:{invoice_id}")
    if cancellable:
        builder.button(
            text=t("btn.cancel_invoice"), callback_data=f"pay:cancel_ask:{invoice_id}"
        )
    builder.button(text=t("btn.to_payments"), callback_data="pay:list:0")
    builder.button(text=t("btn.menu"), callback_data="menu:main")
    builder.adjust(1)
    return builder.as_markup()


def invoice_cancel_confirm(*, invoice_id: int) -> InlineKeyboardMarkup:
    """Подтверждение отмены счёта.

    Отмена не трогает деньги, но убивает ссылку, по которой клиент собирался
    платить. Поэтому спрашиваем — и второй кнопкой оставляем возможность
    передумать, а не «отмена отмены» через главное меню.
    """
    builder = InlineKeyboardBuilder()
    builder.button(
        text=t("btn.confirm_cancel"), callback_data=f"pay:cancel:{invoice_id}"
    )
    builder.button(text=t("btn.keep"), callback_data=f"pay:card:{invoice_id}")
    builder.adjust(1)
    return builder.as_markup()


def back_to_menu() -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(text=t("btn.back_to_menu"), callback_data="menu:main")
    return builder.as_markup()


def support_button() -> InlineKeyboardMarkup:
    """Кнопка «Поддержка» там, где меню нет: на экране «доступ приостановлен».

    Пока её не было, приостановленный мерчант не мог ничего: middleware
    отвечал «доступ приостановлен» на любой апдейт, включая кнопку поддержки,
    и пауза «до выяснения» означала молчание с обеих сторон.
    """
    builder = InlineKeyboardBuilder()
    builder.button(text=t("btn.support"), callback_data="menu:support")
    builder.adjust(1)
    return builder.as_markup()


def application_entry(*, filled: bool, rejected: bool) -> InlineKeyboardMarkup:
    """Единственная кнопка на экране «заявка на проверке» или «отклонена».

    Почему одна: человеку, который ещё не получил доступ, нажимать больше
    нечего. Меню мерчанта ему не показывается — оно обещало бы то, чего он
    пока не может, а отказ на каждую кнопку читается как поломка.

    Отклонённому кнопка называется иначе («Исправить и отправить заново»):
    для него это не «посмотреть заявку», а единственный путь к доступу.
    """
    builder = InlineKeyboardBuilder()
    if rejected:
        builder.button(
            text=t("app.btn.fix"),
            callback_data="app:show" if filled else "app:start",
        )
    elif filled:
        builder.button(text=t("app.btn.show"), callback_data="app:show")
    else:
        builder.button(text=t("app.btn.fill"), callback_data="app:start")
    builder.adjust(1)
    return builder.as_markup()


def application_menu(*, submitted: bool) -> InlineKeyboardMarkup:
    """Экран заявки: правка одного поля и отправка.

    Правка — отдельной кнопкой на КАЖДОЕ поле, а не общим «заполнить заново».
    Правило владельца: исправление одной строки не должно требовать трёх
    ответов. Здесь оно выполняется буквально: одна кнопка — один вопрос.
    """
    builder = InlineKeyboardBuilder()
    builder.button(text=t("app.btn.edit_what"), callback_data="app:field:what")
    builder.button(text=t("app.btn.edit_link"), callback_data="app:field:link")
    builder.button(text=t("app.btn.edit_flow"), callback_data="app:field:flow")
    builder.button(
        text=t("app.btn.resubmit") if submitted else t("app.btn.submit"),
        callback_data="app:submit",
    )
    builder.adjust(1)
    return builder.as_markup()


def application_prompt() -> InlineKeyboardMarkup:
    """Кнопка под вопросом формы: вернуться к заявке, не потеряв введённое."""
    builder = InlineKeyboardBuilder()
    builder.button(text=t("app.btn.back"), callback_data="app:show")
    builder.adjust(1)
    return builder.as_markup()


def cancel_only() -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(text=t("btn.cancel"), callback_data="nav:cancel")
    return builder.as_markup()


def wallets_menu(wallets: list[Wallet]) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(text=t("btn.add_wallet"), callback_data="wallet:add")
    for wallet in wallets:
        builder.button(
            text=t(
                "btn.disable_wallet",
                network=wallet.network.upper(),
                asset=wallet.asset,
            ),
            callback_data=f"wallet:disable:{wallet.id}",
        )
    builder.button(text=t("btn.back_to_menu"), callback_data="menu:main")
    builder.adjust(1)
    return builder.as_markup()


#: Сети, которые предлагаются продавцу при добавлении кошелька.
#:
#: Сначала здесь был только Tron — сеть, проверенная живыми платежами клиентов.
#: Владелец сервиса открыл все четыре сознательно: пока идёт функциональное
#: тестирование, нужны настоящие переводы во всех сетях, а не в одной. Клиентов
#: у сервиса пока нет, поэтому польза от проверки больше риска.
#:
#: Список всё равно задан явно: сеть, добавленная в реестр активов, не должна
#: сама собой появиться в интерфейсе. И каждая сеть отсюда обязана иметь
#: нормализатор адресов и проверенный актив — это проверяется тестами.
MERCHANT_NETWORKS: tuple[str, ...] = ("tron", "bsc", "ton", "solana")


def network_choices() -> InlineKeyboardMarkup:
    """Сети, которые можно предложить продавцу.

    Сеть попадает в клавиатуру, только если для неё есть проверенный актив
    в реестре: иначе следующий шаг — ввод адреса — упал бы на пустом списке
    активов, и продавец увидел бы ошибку вместо объяснения.
    """
    builder = InlineKeyboardBuilder()
    for network in MERCHANT_NETWORKS:
        if assets_for_network(network):
            builder.button(text=network.upper(), callback_data=f"wallet:net:{network}")
    builder.button(text=t("btn.cancel"), callback_data="wallet:cancel")
    builder.adjust(1)
    return builder.as_markup()


def asset_choices(network: str) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    for asset in assets_for_network(network):
        builder.button(
            text=t("btn.asset_choice", symbol=asset.symbol, decimals=asset.decimals),
            callback_data=f"wallet:asset:{network}:{asset.symbol}",
        )
    builder.button(text=t("btn.cancel"), callback_data="wallet:cancel")
    builder.adjust(1)
    return builder.as_markup()


def keys_menu(keys: list[ApiKey]) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(text=t("btn.issue_key"), callback_data="key:issue")
    for key in keys:
        if key.revoked_at is None:
            builder.button(
                text=t("btn.revoke_key", prefix=key.prefix),
                callback_data=f"key:revoke:{key.id}",
            )
    builder.button(text=t("btn.back_to_menu"), callback_data="menu:main")
    builder.adjust(1)
    return builder.as_markup()


def webhook_menu(
    merchant: Merchant, failed: Sequence[WebhookDelivery] = ()
) -> InlineKeyboardMarkup:
    """Меню вебхука. Кнопки повтора показываются только для проваленных.

    «ПОКАЗАТЬ СЕКРЕТ» И «СМЕНИТЬ СЕКРЕТ» ПОКАЗЫВАЮТСЯ ПО СЕКРЕТУ, А НЕ ПО URL.
    Раньше обе жили в ветке «URL задан», а подпись экрана при существующем
    секрете говорила «нажмите «Показать секрет»» — и в состоянии «секрет есть,
    URL сброшен» обещала кнопку, которой на экране не было. Владелец увидел
    это на живом экране: «нет кнопки посмотреть».
    """
    builder = InlineKeyboardBuilder()
    if merchant.webhook_url:
        builder.button(text=t("btn.hook_change_url"), callback_data="hook:set")
        builder.button(text=t("btn.hook_clear"), callback_data="hook:clear")
    else:
        builder.button(text=t("btn.hook_set_url"), callback_data="hook:set")
    # СЕКРЕТ ЖИВЁТ ОТДЕЛЬНО ОТ АДРЕСА — и «показать», и «сменить».
    #
    # Раньше «Сменить секрет» стояла в ветке «URL задан». В состоянии «секрет
    # есть, URL сброшен» экран при нерасшифровываемом секрете говорил «нажмите
    # «Перевыпустить»» — и кнопки не было: человек видел инструкцию и тупик.
    # Состояние достижимое и как раз аварийное: сброс URL стирает адрес,
    # а секрет остаётся, и именно его надо перевыпустить, когда ключ
    # шифрования сменился. Без этого события не доставляются вовсе.
    if merchant.webhook_secret_enc:
        builder.button(text=t("btn.hook_show"), callback_data="hook:show")
        builder.button(text=t("btn.hook_rotate"), callback_data="hook:rotate")
    for delivery in failed:
        builder.button(
            text=t("btn.hook_resend", number=delivery.id),
            callback_data=f"hook:resend:{delivery.id}",
        )
    builder.button(text=t("btn.back_to_menu"), callback_data="menu:main")
    builder.adjust(1)
    return builder.as_markup()


def unmatched_menu(transfers: list[UnmatchedTransfer]) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    for transfer in transfers:
        builder.button(
            text=t("btn.bind_transfer", number=transfer.id),
            callback_data=f"unm:bind:{transfer.id}",
        )
    builder.button(text=t("btn.back_to_menu"), callback_data="menu:main")
    builder.adjust(1)
    return builder.as_markup()
