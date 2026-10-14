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
    builder.button(text="⛓ Сети", callback_data="admin:networks")
    builder.button(text="🔄 Обновить", callback_data="admin:main")
    builder.button(text="🕓 Журнал", callback_data="admin:journal")
    builder.button(text="🏠 В меню", callback_data="menu:main")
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


def _mark(row: MerchantRow) -> str:
    return {"active": "✅", "suspended": "⏸", "blocked": "⛔️"}.get(
        getattr(row.status, "value", str(row.status)), "❔"
    )
