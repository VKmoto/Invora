"""Клавиатуры админ-пульта.

Все экраны пульта — инлайн и живут в одном сообщении (см. `bot/ui.py`).
Списки листаются, а не вываливаются простынёй: на телефоне длинный список
кнопок превращается в поиск нужной строки глазами.

`callback_data` держится коротким: Telegram ограничивает его 64 байтами,
и «admin:merchant:status:12:suspended» уже впритык.
"""

from __future__ import annotations

from aiogram.types import InlineKeyboardMarkup
from aiogram.utils.keyboard import InlineKeyboardBuilder

from invora.services.admin import MerchantRow

#: Сколько кнопок-строк с мерчантами помещается на странице.
MERCHANTS_PER_PAGE = 8


def admin_menu(*, has_merchants: bool = True) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    if has_merchants:
        builder.button(text="👥 Мерчанты", callback_data="admin:merchants:0")
    builder.button(text="🧾 Платежи", callback_data="admin:invoices:0")
    builder.button(text="⚠️ Несопоставленные", callback_data="admin:unmatched:0")
    builder.button(text="📤 Очередь", callback_data="admin:queue")
    builder.button(text="💼 Наши адреса", callback_data="admin:vault")
    builder.button(text="⛓ Сети", callback_data="admin:networks")
    builder.button(text="🔄 Обновить", callback_data="admin:main")
    builder.button(text="🕓 Журнал", callback_data="admin:journal")
    builder.button(text="🏠 В меню", callback_data="menu:main")
    builder.adjust(1)
    return builder.as_markup()


def invoices_list(rows: list, *, page: int, pages: int) -> InlineKeyboardMarkup:
    """Список инвойсов.

    Кнопок-строк здесь нет намеренно: инвойс — это запись для чтения, а не
    действие, и открывать в нём нечего. Для разбора конкретного случая есть
    поиск по номеру, он появится рядом со списком.
    """
    builder = InlineKeyboardBuilder()
    navigation = InlineKeyboardBuilder()
    if page > 0:
        navigation.button(text="◀️", callback_data=f"admin:invoices:{page - 1}")
    if page + 1 < pages:
        navigation.button(text="▶️", callback_data=f"admin:invoices:{page + 1}")
    navigation.button(text="🔍 По номеру", callback_data="admin:find_invoice")
    navigation.button(text="🏠 Пульт", callback_data="admin:main")
    navigation.adjust(2, 1, 1)
    builder.attach(navigation)
    return builder.as_markup()


def unmatched_list(rows: list, *, page: int, pages: int) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    for row in rows:
        title = row.merchant_title or f"id {row.merchant_telegram_id}"
        builder.button(
            text=f"#{row.id} · {row.amount_raw} · {title[:18]}",
            callback_data=f"admin:unmatched_card:{row.id}",
        )
    builder.adjust(1)

    navigation = InlineKeyboardBuilder()
    if page > 0:
        navigation.button(text="◀️", callback_data=f"admin:unmatched:{page - 1}")
    if page + 1 < pages:
        navigation.button(text="▶️", callback_data=f"admin:unmatched:{page + 1}")
    navigation.button(text="🏠 Пульт", callback_data="admin:main")
    navigation.adjust(2, 1)
    builder.attach(navigation)
    return builder.as_markup()


def unmatched_card(*, transfer_id: int, page: int = 0) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(text="🔗 Привязать к инвойсу", callback_data=f"admin:bind:{transfer_id}")
    builder.button(text="◀️ К списку", callback_data=f"admin:unmatched:{page}")
    builder.adjust(1)
    return builder.as_markup()


def bind_prompt(*, transfer_id: int) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(text="Отмена", callback_data=f"admin:unmatched_card:{transfer_id}")
    builder.adjust(1)
    return builder.as_markup()


def queue(state) -> InlineKeyboardMarkup:  # noqa: ANN001 — состояние очереди
    builder = InlineKeyboardBuilder()
    for item in state.failed_recent:
        builder.button(
            text=f"🔁 Повторить #{item.id} ({item.event_type[:16]})",
            callback_data=f"admin:requeue:{item.id}",
        )
    if state.failed_recent:
        builder.adjust(1)
    builder.button(text="🔄 Обновить", callback_data="admin:queue")
    builder.button(text="🏠 Пульт", callback_data="admin:main")
    builder.adjust(1)
    return builder.as_markup()


def package_choice(merchant_id: int) -> InlineKeyboardMarkup:
    """Какой пакет начислить мерчанту.

    Сумма берётся из тарифа, а не вводится руками: ошибка в цифре здесь
    означала бы неверный баланс, а показанная и начисленная суммы обязаны
    совпадать. Импорт внутри функции — чтобы не заводить связь клавиатур
    с тарифами на уровне модуля ради одной кнопки.
    """
    from invora.core.tariffs import format_amount, packages

    builder = InlineKeyboardBuilder()
    for package in packages():
        builder.button(
            text=(
                f"{package.title} · {package.invoices} инвойсов · "
                f"{format_amount(package.price_minor)} USDT"
            ),
            callback_data=f"admin:credit:{merchant_id}:{package.id}",
        )
    builder.button(text="◀️ К мерчанту", callback_data=f"admin:merchant:{merchant_id}")
    builder.adjust(1)
    return builder.as_markup()


def merchants_list(
    rows: list[MerchantRow], *, page: int, pages: int
) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    for row in rows:
        title = row.title or f"id {row.telegram_id}"
        builder.button(text=f"{_mark(row)}{title[:28]}", callback_data=f"admin:merchant:{row.id}")
    builder.adjust(1)

    navigation = InlineKeyboardBuilder()
    if page > 0:
        navigation.button(text="◀️", callback_data=f"admin:merchants:{page - 1}")
    if page + 1 < pages:
        navigation.button(text="▶️", callback_data=f"admin:merchants:{page + 1}")
    navigation.button(text="🏠 Пульт", callback_data="admin:main")
    navigation.adjust(2, 1)
    builder.attach(navigation)
    return builder.as_markup()


def merchant_card(*, merchant_id: int, is_active: bool, page: int) -> InlineKeyboardMarkup:
    """Карточка мерчанта: действия зависят от текущего состояния.

    Показывается только то, что имеет смысл сейчас: у активного мерчанта —
    «приостановить», у приостановленного — «возобновить». Кнопка, которая
    ничего не изменит, только путает.
    """
    builder = InlineKeyboardBuilder()
    if is_active:
        builder.button(text="⏸ Приостановить", callback_data=f"admin:suspend:{merchant_id}")
    else:
        builder.button(text="▶️ Возобновить", callback_data=f"admin:resume:{merchant_id}")
    builder.button(text="💳 Начислить пакет", callback_data=f"admin:credit:{merchant_id}")
    builder.button(text="◀️ К списку", callback_data=f"admin:merchants:{page}")
    builder.adjust(1)
    return builder.as_markup()


def confirm_status(*, merchant_id: int, target: str, page: int) -> InlineKeyboardMarkup:
    """Подтверждение опасного действия.

    Кнопка подтверждения называет действие, а не говорит «да»: человек,
    прокрутивший экран не читая, всё равно увидит, на что нажимает.
    """
    builder = InlineKeyboardBuilder()
    label = "⏸ Да, приостановить" if target == "suspended" else "▶️ Да, возобновить"
    builder.button(
        text=label, callback_data=f"admin:apply:{target}:{merchant_id}:{page}"
    )
    builder.button(text="Отмена", callback_data=f"admin:merchant:{merchant_id}")
    builder.adjust(1)
    return builder.as_markup()


def networks(heads_loaded: bool) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(
        text="🔄 Проверить цепи" if not heads_loaded else "🔄 Проверить снова",
        callback_data="admin:check",
    )
    builder.button(text="🏠 Пульт", callback_data="admin:main")
    builder.adjust(1)
    return builder.as_markup()


def back_to_admin() -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(text="🏠 Пульт", callback_data="admin:main")
    builder.adjust(1)
    return builder.as_markup()


def vault_list(rows: list) -> InlineKeyboardMarkup:
    """Список запомненных адресов: по кнопке на адрес плюс добавление."""
    builder = InlineKeyboardBuilder()
    for row in rows:
        builder.button(
            text=f"{row.network} · {row.title[:26]}",
            callback_data=f"admin:vault_card:{row.id}",
        )
    builder.adjust(1)

    navigation = InlineKeyboardBuilder()
    navigation.button(text="➕ Запомнить адрес", callback_data="admin:vault_add")
    navigation.button(text="🔄 Обновить балансы", callback_data="admin:vault")
    navigation.button(text="🏠 Пульт", callback_data="admin:main")
    navigation.adjust(1)
    builder.attach(navigation)
    return builder.as_markup()


def vault_networks() -> InlineKeyboardMarkup:
    """Сети, для которых есть адаптер: только они и могут быть запомнены."""
    builder = InlineKeyboardBuilder()
    for network in ("tron", "bsc", "ton", "solana"):
        builder.button(text=network.upper(), callback_data=f"admin:vault_net:{network}")
    builder.button(text="Отмена", callback_data="admin:vault")
    builder.adjust(2, 2, 1)
    return builder.as_markup()


def vault_card(*, address_id: int, events: list, is_ours: bool) -> InlineKeyboardMarkup:
    """Карточка адреса: переводы и учёт дохода.

    В callback-данных кнопки зачисления лежит НЕ индекс в списке, а начало
    хеша транзакции ВМЕСТЕ с номером лога. Индекс — это ссылка на состояние
    диалога, которое могло смениться: человек открыл другой адрес, а потом
    нажал кнопку из старого сообщения, и зачислился бы совсем другой перевод.
    Номер лога нужен потому, что в одной транзакции может быть несколько
    переводов на один адрес, и по одному началу хеша они неразличимы.
    """
    builder = InlineKeyboardBuilder()
    for event in events:
        builder.button(
            text=f"💳 Зачислить {event.amount_raw} ({event.tx_hash[:8]}…)",
            callback_data=(
                f"admin:vault_credit:{address_id}:{event.tx_hash[:12]}:{event.log_index}"
            ),
        )
    if events:
        builder.adjust(1)
    builder.button(
        text="🗑 Убрать из памяти", callback_data=f"admin:vault_forget:{address_id}"
    )
    builder.button(text="◀️ К адресам", callback_data="admin:vault")
    builder.adjust(1)
    return builder.as_markup()


def vault_kind_prompt(*, network: str) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(text="Отмена", callback_data="admin:vault")
    builder.adjust(1)
    return builder.as_markup()


def _mark(row: MerchantRow) -> str:
    return {"active": "✅", "suspended": "⏸", "blocked": "⛔️"}.get(
        getattr(row.status, "value", str(row.status)), "❔"
    )
