"""Клавиатуры админ-пульта.

Все экраны пульта — инлайн и живут в одном сообщении (см. `bot/ui.py`).
Списки листаются, а не вываливаются простынёй: на телефоне длинный список
кнопок превращается в поиск нужной строки глазами.

`callback_data` держится коротким: Telegram ограничивает его 64 байтами,
и «admin:merchant:status:12:suspended» уже впритык.

Подписи кнопок берутся из каталога (`i18n`), как и в меню мерчанта:
пульт тоже интерфейс, и язык у него тот же — язык владельца сервиса.
"""

from __future__ import annotations

from aiogram.types import InlineKeyboardMarkup
from aiogram.utils.keyboard import InlineKeyboardBuilder

from invora.i18n import package_title, t
from invora.services.admin import MerchantRow, PendingRow

#: Сколько кнопок-строк с мерчантами помещается на странице.
MERCHANTS_PER_PAGE = 8


def admin_menu(
    *, has_merchants: bool = True, pending_total: int = 0
) -> InlineKeyboardMarkup:
    """Меню пульта.

    Счётчик заявок стоит в подписи кнопки, а не отдельной строкой экрана:
    о неразобранной заявке надо узнать ДО того, как открыл раздел, иначе
    напоминание не работает. Ноль тоже показывается — пустая кнопка выглядит
    как «счётчика нет», а «Заявки (0)» отвечает на вопрос честно.
    """
    builder = InlineKeyboardBuilder()
    if has_merchants:
        builder.button(text=t("adm.merchants"), callback_data="admin:merchants:0")
    builder.button(text=t("adm.pending", count=pending_total), callback_data="admin:pending:0")
    builder.button(text=t("adm.invoices"), callback_data="admin:invoices:0")
    builder.button(text=t("adm.unmatched"), callback_data="admin:unmatched:0")
    builder.button(text=t("adm.queue"), callback_data="admin:queue")
    builder.button(text=t("adm.vault"), callback_data="admin:vault")
    builder.button(text=t("adm.networks"), callback_data="admin:networks")
    # Копия по запросу: не ждать двух ночи, чтобы проверить, что механизм жив.
    builder.button(text=t("adm.backup"), callback_data="admin:backup")
    builder.button(text=t("adm.refresh"), callback_data="admin:main")
    builder.button(text=t("adm.journal"), callback_data="admin:journal")
    builder.button(text=t("adm.to_menu"), callback_data="menu:main")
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
    navigation.button(text=t("adm.find_by_number"), callback_data="admin:find_invoice")
    navigation.button(text=t("adm.to_console"), callback_data="admin:main")
    navigation.adjust(2, 1, 1)
    builder.attach(navigation)
    return builder.as_markup()


def unmatched_list(rows: list, *, page: int, pages: int) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    for row in rows:
        title = row.merchant_title or f"id {row.merchant_telegram_id}"
        builder.button(
            text=t(
                "adm.unmatched_row",
                number=row.id,
                amount=row.amount_raw,
                title=title[:18],
            ),
            callback_data=f"admin:unmatched_card:{row.id}",
        )
    builder.adjust(1)

    navigation = InlineKeyboardBuilder()
    if page > 0:
        navigation.button(text="◀️", callback_data=f"admin:unmatched:{page - 1}")
    if page + 1 < pages:
        navigation.button(text="▶️", callback_data=f"admin:unmatched:{page + 1}")
    navigation.button(text=t("adm.to_console"), callback_data="admin:main")
    navigation.adjust(2, 1)
    builder.attach(navigation)
    return builder.as_markup()


def unmatched_card(*, transfer_id: int, page: int = 0) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(
        text=t("adm.bind_to_invoice"), callback_data=f"admin:bind:{transfer_id}"
    )
    builder.button(text=t("adm.to_list"), callback_data=f"admin:unmatched:{page}")
    builder.adjust(1)
    return builder.as_markup()


def bind_prompt(*, transfer_id: int) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(text=t("adm.cancel"), callback_data=f"admin:unmatched_card:{transfer_id}")
    builder.adjust(1)
    return builder.as_markup()


def queue(state) -> InlineKeyboardMarkup:  # noqa: ANN001 — состояние очереди
    builder = InlineKeyboardBuilder()
    for item in state.failed_recent:
        builder.button(
            text=t("adm.requeue", number=item.id, event=item.event_type[:16]),
            callback_data=f"admin:requeue:{item.id}",
        )
    if state.failed_recent:
        builder.adjust(1)
    builder.button(text=t("adm.refresh"), callback_data="admin:queue")
    builder.button(text=t("adm.to_console"), callback_data="admin:main")
    builder.adjust(1)
    return builder.as_markup()


def package_choice(merchant_id: int) -> InlineKeyboardMarkup:
    """Какой пакет начислить мерчанту.

    Сумма берётся из тарифа, а не вводится руками: ошибка в цифре здесь
    означала бы неверный баланс, а показанная и начисленная суммы обязаны
    совпадать. Импорт внутри функции — чтобы не заводить связь клавиатур
    с тарифами на уровне модуля ради одной кнопки.
    """
    from invora.core.tariffs import CURRENCY, format_price, packages

    builder = InlineKeyboardBuilder()
    for package in packages():
        builder.button(
            text=t(
                "adm.package_choice",
                title=package_title(package.id, package.title),
                invoices=package.invoices,
                price=format_price(package.price_minor),
                currency=CURRENCY,
            ),
            callback_data=f"admin:credit:{merchant_id}:{package.id}",
        )
    builder.button(text=t("adm.to_merchant"), callback_data=f"admin:merchant:{merchant_id}")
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
    navigation.button(text=t("adm.to_console"), callback_data="admin:main")
    navigation.adjust(2, 1)
    builder.attach(navigation)
    return builder.as_markup()


def merchant_card(*, merchant_id: int, is_active: bool, page: int) -> InlineKeyboardMarkup:
    """Карточка мерчанта: действия зависят от текущего состояния.

    Показывается только то, что имеет смысл сейчас: у активного мерчанта —
    «приостановить», у приостановленного — «возобновить». Кнопка, которая
    ничего не изменит, только путает.

    «Написать» есть у ЛЮБОГО состояния: при выборочной проверке владелец
    задаёт вопрос именно тому, кого проверяет, и чаще всего — одобренному
    или приостановленному, а не тому, кто ждёт решения.
    """
    builder = InlineKeyboardBuilder()
    if is_active:
        builder.button(
            text=t("adm.suspend"), callback_data=f"admin:suspend:{merchant_id}"
        )
    else:
        builder.button(
            text=t("adm.resume"), callback_data=f"admin:resume:{merchant_id}"
        )
    builder.button(text=t("adm.write"), callback_data=f"admin:write:{merchant_id}")
    builder.button(text=t("adm.credit"), callback_data=f"admin:credit:{merchant_id}")
    builder.button(text=t("adm.to_list"), callback_data=f"admin:merchants:{page}")
    builder.adjust(1)
    return builder.as_markup()


def write_prompt(*, merchant_id: int) -> InlineKeyboardMarkup:
    """Кнопка под приглашением написать: вернуться в карточку, ничего не отправив."""
    builder = InlineKeyboardBuilder()
    builder.button(
        text=t("adm.cancel"), callback_data=f"admin:merchant:{merchant_id}"
    )
    builder.adjust(1)
    return builder.as_markup()


def pending_list(rows: list[PendingRow], *, page: int, pages: int) -> InlineKeyboardMarkup:
    """Заявки на модерацию: по две кнопки на каждую.

    Номер заявки есть и в подписи, и в callback: подпись отвечает на вопрос
    «кого я сейчас одобряю», а номер в данных — на вопрос «к кому относится
    нажатие», и второе не выводится из текста кнопки никогда.
    """
    builder = InlineKeyboardBuilder()
    for row in rows:
        builder.button(
            text=t("adm.pending.approve", number=row.id),
            callback_data=f"admin:approve:{row.id}",
        )
        builder.button(
            text=t("adm.pending.reject", number=row.id),
            callback_data=f"admin:reject:{row.id}",
        )
    if rows:
        # Пара «одобрить/отклонить» в одной строке: так видно, что эти две
        # кнопки относятся к одному человеку, а не к соседним.
        builder.adjust(2)

    navigation = InlineKeyboardBuilder()
    if page > 0:
        navigation.button(text="◀️", callback_data=f"admin:pending:{page - 1}")
    if page + 1 < pages:
        navigation.button(text="▶️", callback_data=f"admin:pending:{page + 1}")
    navigation.button(text=t("adm.to_console"), callback_data="admin:main")
    navigation.adjust(2, 1)
    builder.attach(navigation)
    return builder.as_markup()


def reject_prompt() -> InlineKeyboardMarkup:
    """Кнопка на случай, когда причину передумали писать.

    Только «Отмена»: с этого экрана ещё ничего не случилось, и других действий
    здесь быть не может. Отмена ведёт обратно в очередь, а не в меню пульта —
    владелец разбирает заявки подряд, и возвращать его на сводку значило бы
    заставлять идти обратно тем же путём.
    """
    builder = InlineKeyboardBuilder()
    builder.button(text=t("adm.cancel"), callback_data="admin:pending:0")
    builder.adjust(1)
    return builder.as_markup()


def pending_jump() -> InlineKeyboardMarkup:
    """Кнопка под уведомлением о новой заявке: сразу в очередь.

    Уведомление приходит владельцу в чат, но решение принимается в пульте.
    Без кнопки путь «уведомление → /admin → Заявки» проходят только
    дисциплинированные, а остальные заявки ждут в очереди без доступа.
    """
    builder = InlineKeyboardBuilder()
    builder.button(
        text=t("adm.notice.application_open"), callback_data="admin:pending:0"
    )
    builder.adjust(1)
    return builder.as_markup()


def confirm_status(*, merchant_id: int, target: str, page: int) -> InlineKeyboardMarkup:
    """Подтверждение опасного действия.

    Кнопка подтверждения называет действие, а не говорит «да»: человек,
    прокрутивший экран не читая, всё равно увидит, на что нажимает.
    """
    builder = InlineKeyboardBuilder()
    label = (
        t("adm.confirm_suspend")
        if target == "suspended"
        else t("adm.confirm_resume")
    )
    builder.button(
        text=label, callback_data=f"admin:apply:{target}:{merchant_id}:{page}"
    )
    builder.button(text=t("adm.cancel"), callback_data=f"admin:merchant:{merchant_id}")
    builder.adjust(1)
    return builder.as_markup()


def networks(heads_loaded: bool) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(
        text=t("adm.check_again") if heads_loaded else t("adm.check_chains"),
        callback_data="admin:check",
    )
    builder.button(text=t("adm.to_console"), callback_data="admin:main")
    builder.adjust(1)
    return builder.as_markup()


def back_to_admin() -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(text=t("adm.to_console"), callback_data="admin:main")
    builder.adjust(1)
    return builder.as_markup()


def vault_list(rows: list) -> InlineKeyboardMarkup:
    """Список запомненных адресов: по кнопке на адрес плюс добавление."""
    builder = InlineKeyboardBuilder()
    for row in rows:
        builder.button(
            text=t("adm.vault_row", network=row.network, title=row.title[:26]),
            callback_data=f"admin:vault_card:{row.id}",
        )
    builder.adjust(1)

    navigation = InlineKeyboardBuilder()
    navigation.button(text=t("adm.remember_address"), callback_data="admin:vault_add")
    navigation.button(text=t("adm.refresh_balances"), callback_data="admin:vault")
    navigation.button(text=t("adm.to_console"), callback_data="admin:main")
    navigation.adjust(1)
    builder.attach(navigation)
    return builder.as_markup()


def vault_networks() -> InlineKeyboardMarkup:
    """Сети, для которых есть адаптер: только они и могут быть запомнены."""
    builder = InlineKeyboardBuilder()
    for network in ("tron", "bsc", "ton", "solana"):
        builder.button(text=network.upper(), callback_data=f"admin:vault_net:{network}")
    builder.button(text=t("adm.cancel"), callback_data="admin:vault")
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
            text=t(
                "adm.credit_transfer",
                amount=event.amount_raw,
                hash=event.tx_hash[:8],
            ),
            callback_data=(
                f"admin:vault_credit:{address_id}:{event.tx_hash[:12]}:{event.log_index}"
            ),
        )
    if events:
        builder.adjust(1)
    builder.button(
        text=t("adm.forget"), callback_data=f"admin:vault_forget:{address_id}"
    )
    builder.button(text=t("adm.to_addresses"), callback_data="admin:vault")
    builder.adjust(1)
    return builder.as_markup()


def vault_kind_prompt(*, network: str) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(text=t("adm.cancel"), callback_data="admin:vault")
    builder.adjust(1)
    return builder.as_markup()


def _mark(row: MerchantRow) -> str:
    return {
        "active": "✅",
        "suspended": "⏸",
        "blocked": "⛔️",
        "rejected": "🚫",
    }.get(getattr(row.status, "value", str(row.status)), "❔")
