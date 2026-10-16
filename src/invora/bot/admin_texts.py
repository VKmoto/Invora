"""Тексты админ-пульта.

Отдельно от `texts.py`, потому что это другая поверхность и другой читатель.
Тексты для мерчанта объясняют, что делать; тексты пульта — что происходит.
Смешивать их в одном модуле значит через месяц разбираться, какой из двух
абзацев про инвойсы актуален.

Правила те же, что и в мерчантском боте: экранирование приходит из `esc`,
суммы — через `money`, секреты здесь не показываются никогда.
"""

from __future__ import annotations

from invora.core.money import format_raw
from invora.core.tariffs import CURRENCY, DECIMALS
from invora.bot.texts import esc, short_hash
from invora.services.admin import (
    InvoiceRow,
    MerchantCard,
    MerchantRow,
    NetworkState,
    QueueState,
    ServiceSummary,
    UnmatchedRow,
    format_moment,
)

#: Сколько строк истории показывать на экране.
ACTIONS_ON_SCREEN = 8


def admin_menu_text(summary: ServiceSummary) -> str:
    lines = [
        "🛠 <b>Пульт Invora</b>",
        "",
        f"👥 Мерчантов: <b>{summary.merchants_total}</b> "
        f"(активных {summary.merchants_active}, "
        f"приостановлено {summary.merchants_suspended})",
        f"👛 Кошельков активно: <b>{summary.wallets_active}</b>",
        f"🧾 Инвойсов в работе: <b>{summary.invoices_pending}</b>, "
        f"оплачено всего: <b>{summary.invoices_paid}</b>",
        f"📈 Оплачено за сутки: <b>{summary.paid_24h}</b>, за неделю: {summary.paid_7d}",
    ]

    if summary.volume_24h:
        lines.append("")
        lines.append("💰 <b>Оборот за сутки</b>")
        for volume in summary.volume_24h[:6]:
            amount = format_raw(volume.amount_raw, volume.decimals)
            lines.append(
                f"   • {esc(amount)} {esc(volume.asset)} "
                f"({esc(volume.network)}) — {volume.invoices} инв."
            )
    else:
        lines.append("")
        lines.append("💰 Оборот за сутки: пусто")

    lines.append("")
    if summary.unmatched_open:
        lines.append(f"⚠️ Несопоставленных: <b>{summary.unmatched_open}</b>")
    else:
        lines.append("⚠️ Несопоставленных: нет")
    lines.append(
        f"📤 Доставок: в очереди {summary.deliveries_pending}, "
        f"с ошибкой <b>{summary.deliveries_failed}</b>"
    )

    if summary.networks:
        lines.append("")
        lines.append("⛓ <b>Курсоры сетей</b>")
        for state in summary.networks:
            lines.append(
                f"   • {esc(state.network)}: {state.cursor} "
                f"({format_moment(state.updated_at)})"
            )
    else:
        lines.append("")
        lines.append("⛓ Ни одна сеть ещё не читалась")

    if summary.last_actions:
        lines.append("")
        lines.append("🕓 <b>Последние действия</b>")
        for action in summary.last_actions[:3]:
            lines.append(f"   • {esc(action.action)} {esc(_target_of(action))}")

    return "\n".join(lines)


def _target_of(action) -> str:  # noqa: ANN001 — строка журнала
    meta = action.meta or {}
    return str(meta.get("target") or "")


def networks_text(
    states: list[NetworkState], heads: dict[str, int | None], enabled: set[str]
) -> str:
    """Состояние сетей. Вершина цепи запрашивается только по кнопке.

    Отставание считается здесь, а не в базе: в базе лежит курсор, а вершина
    известна только сети. Показывать вместо вершины вопросительный знак честнее,
    чем подставлять устаревшее значение и делать вид, что оно свежее.
    """
    if not states and not enabled:
        return "⛓ <b>Сети</b>\n\nНи одна сеть не включена."

    lines = ["⛓ <b>Сети</b>", ""]
    for network in sorted(enabled | {state.network for state in states}):
        state = next((item for item in states if item.network == network), None)
        mark = "✅" if network in enabled else "⛔️"
        if state is None:
            # Сети ещё не читались, но это не значит, что о ней нечего сказать:
            # доступность цепи проверяется кнопкой и не зависит от курсора.
            head = heads.get(network)
            tail = ""
            if head is not None:
                tail = f", вершина цепи {head}"
            elif network in heads:
                tail = ", вершину получить НЕ УДАЛОСЬ"
            lines.append(
                f"{mark} <b>{esc(network)}</b>: курсора нет, чтение не начиналось{tail}"
            )
            continue
        head = heads.get(network)
        lag = ""
        if head is not None:
            lag = f", отставание <b>{max(0, head - state.cursor)}</b>"
        elif network in heads:
            lag = ", вершину получить не удалось"
        lines.append(
            f"{mark} <b>{esc(network)}</b>: курсор {state.cursor}{lag}\n"
            f"   обновлён {format_moment(state.updated_at)}"
        )
    return "\n".join(lines)


def merchants_text(rows: list[MerchantRow], *, page: int, total: int, pages: int) -> str:
    if not rows:
        return "👥 <b>Мерчанты</b>\n\nПока ни одного."
    lines = [
        f"👥 <b>Мерчанты</b> — всего {total}, страница {page + 1} из {max(1, pages)}",
        "",
    ]
    for row in rows:
        status = {
            "active": "✅",
            "suspended": "⏸",
            "blocked": "⛔️",
        }.get(getattr(row.status, "value", str(row.status)), "?")
        title = row.title or f"id {row.telegram_id}"
        lines.append(
            f"{status} <b>{esc(title)}</b>\n"
            f"   <code>{row.telegram_id}</code> · {esc(row.plan)} · "
            f"кошельков {row.wallets}, инвойсов {row.invoices} (оплачено {row.paid})"
        )
    return "\n".join(lines)


def merchant_card_text(card: MerchantCard) -> str:
    merchant = card.merchant
    status = getattr(merchant.status, "value", str(merchant.status))
    plan = getattr(merchant.plan, "value", str(merchant.plan))
    lines = [
        f"👤 <b>{esc(merchant.title or 'без имени')}</b>",
        f"Telegram: <code>{merchant.telegram_id}</code>",
        f"Состояние: {esc(status)} · тариф: {esc(plan)}",
        f"Подключён: {format_moment(merchant.created_at)}",
        "",
        f"👛 Кошельков: {len(card.wallets)}",
    ]
    for wallet in card.wallets[:6]:
        mark = "✅" if wallet.is_active else "⏸"
        lines.append(
            f"   {mark} {esc(wallet.network)}/{esc(wallet.asset)} "
            f"<code>{esc(short_hash(wallet.address, 14))}</code>"
        )
    lines += [
        "",
        f"🧾 Инвойсов: {card.invoices_total}, оплачено: {card.invoices_paid}",
        f"⚠️ Несопоставленных: {card.unmatched_open}",
        # Баланс показывается в человеческих единицах и с монетой. Голое число
        # младших единиц оператор читает как «пять миллионов» и однажды
        # начислит не ту сумму — в миллион раз больше нужной.
        "💳 Баланс: "
        f"<b>{format_raw(card.balance_minor, DECIMALS)} {esc(CURRENCY)}</b>",
    ]
    if card.ledger:
        lines.append("")
        lines.append("💳 <b>Движения баланса</b>")
        for entry in card.ledger[:3]:
            kind = getattr(entry.kind, "value", str(entry.kind))
            decimals = getattr(entry, "decimals", None) or DECIMALS
            sign = "+" if entry.amount_minor >= 0 else "−"
            lines.append(
                f"   • {esc(kind)} {sign}"
                f"{format_raw(abs(entry.amount_minor), decimals)} "
                f"{esc(entry.currency)} — {format_moment(entry.created_at)}"
            )
    if card.last_actions:
        lines.append("")
        lines.append("🕓 <b>Действия по нему</b>")
        for action in card.last_actions[:3]:
            lines.append(f"   • {esc(action.action)} — {format_moment(action.created_at)}")
    return "\n".join(lines)


def confirm_status_text(row: MerchantRow, *, target: str) -> str:
    """Подтверждение опасного действия: что именно произойдёт.

    Текст называется «что произойдёт», а не «вы уверены?»: второе ничего
    не сообщает и приучило людей нажимать «да» не читая.
    """
    title = row.title or f"id {row.telegram_id}"
    if target == "suspended":
        consequence = (
            "Мерчант перестанет пользоваться ботом, а API вернёт отказ.\n"
            "<b>Уже оплаченные инвойсы это не затрагивает</b>: деньги, которые "
            "уже в пути, дойдут, и уведомления по ним уйдут."
        )
        question = "Приостановить?"
    else:
        consequence = "Доступ вернётся сразу, данные не менялись."
        question = "Возобновить?"
    return (
        f"⚠️ <b>{question}</b>\n\n"
        f"Мерчант: <b>{esc(title)}</b> (<code>{row.telegram_id}</code>)\n\n"
        f"{consequence}\n\n"
        "Действие попадёт в журнал пульта."
    )


def invoices_text(
    rows: list[InvoiceRow], *, page: int, total: int, pages: int
) -> str:
    if not rows:
        return "🧾 <b>Инвойсы</b>\n\nПока ни одного."
    lines = [
        f"🧾 <b>Инвойсы</b> — всего {total}, страница {page + 1} из {max(1, pages)}",
        "",
    ]
    for row in rows:
        mark = {
            "paid": "✅",
            "pending": "⏳",
            "partial": "🟡",
            "confirming": "🔵",
            "expired": "⌛️",
            "cancelled": "🚫",
        }.get(row.status, "❔")
        owner = row.merchant_title or f"id {row.merchant_telegram_id}"
        lines.append(
            f"{mark} <code>{esc(row.public_id)}</code> — "
            f"{format_raw(row.amount_raw, row.decimals)} {esc(row.asset)} "
            f"({esc(row.network)})\n"
            f"   {esc(owner)} · получено {format_raw(row.received_raw, row.decimals)} · "
            f"{esc(row.status)} · {format_moment(row.created_at)}"
        )
    return "\n".join(lines)


def unmatched_text(
    rows: list[UnmatchedRow], *, page: int, total: int, pages: int
) -> str:
    if not rows:
        return "⚠️ <b>Несопоставленные</b>\n\nПусто: все входящие переводы разобраны."
    lines = [
        f"⚠️ <b>Несопоставленные</b> — всего {total}, "
        f"страница {page + 1} из {max(1, pages)}",
        "",
        "<i>Деньги на адресах мерчантов. Привязка зачисляет их на инвойс.</i>",
        "",
    ]
    for row in rows:
        owner = row.merchant_title or f"id {row.merchant_telegram_id}"
        line = (
            f"<b>#{row.id}</b> — {format_raw(row.amount_raw, row.decimals)} "
            f"{esc(row.asset)} ({esc(row.network)})\n"
            f"   {esc(owner)} · {format_moment(row.created_at)}"
        )
        if row.comment:
            # Подсказка плательщика — первое, на что здесь смотрят.
            line += f"\n   💬 <i>{esc(row.comment)}</i>"
        lines.append(line)
    return "\n".join(lines)


def unmatched_card_text(row: UnmatchedRow, *, pending: bool) -> str:
    lines = [
        f"⚠️ <b>Перевод #{row.id}</b>",
        "",
        f"Мерчант: <b>{esc(row.merchant_title or f'id {row.merchant_telegram_id}')}</b>",
        f"Сумма: <b>{format_raw(row.amount_raw, row.decimals)} {esc(row.asset)}</b> "
        f"({esc(row.network)})",
        f"От: <code>{esc(row.from_address)}</code>",
        f"tx: <code>{esc(short_hash(row.tx_hash, 20))}</code>, блок {row.block_number}",
        f"Когда: {format_moment(row.created_at)}",
    ]
    if row.comment:
        lines += ["", f"💬 Плательщик написал: <i>{esc(row.comment)}</i>"]
    if pending:
        lines += [
            "",
            "Пришлите номер инвойса этого же мерчанта, чтобы зачислить перевод.",
        ]
    return "\n".join(lines)


def queue_text(state: QueueState) -> str:
    lines = [
        "📤 <b>Очередь вебхуков</b>",
        "",
        f"В очереди: <b>{state.pending}</b>",
        f"Доставлено: {state.delivered}",
        f"С ошибкой: <b>{state.failed}</b>",
    ]
    if state.oldest_pending_at:
        lines.append(f"Самая старая в очереди: {format_moment(state.oldest_pending_at)}")
    if state.failed_recent:
        lines += ["", "❌ <b>Последние ошибки</b>"]
        for item in state.failed_recent:
            owner = item.merchant_title or f"id {item.merchant_id}"
            reason = item.error or (
                f"код {item.status_code}" if item.status_code else "причина не записана"
            )
            lines.append(
                f"• <code>{esc(item.event_type)}</code> — {esc(owner)}\n"
                f"   попыток {item.attempt}, {esc(reason[:120])}"
            )
    elif state.failed == 0:
        lines += ["", "Ошибок нет."]
    return "\n".join(lines)


def balance_lines(balances: list) -> list[str]:  # noqa: ANN001
    """Строки балансов: сначала то, что мы принимаем, потом монета сети.

    ПОЧЕМУ ТАКОЙ ПОРЯДОК И ПОЧЕМУ НИЧЕГО НЕ ПРЯЧЕТСЯ. Адрес приёма существует
    ради USDT, а монета сети (TRX, BNB, TON, SOL) в оплату не идёт вовсе —
    она лишь отвечает на вопрос «есть ли чем оплатить комиссию». Раньше строка
    токена с нулём пряталась, и на свежем адресе было видно ровно «0 TRX»:
    владелец справедливо решил, что сервис принимает не то, что обещано.
    Теперь принятый актив виден всегда, а монета сети подписана честно.

    Разделение делается по контракту: пустой контракт — это монета сети
    (`chains/base.py`, поле `Balance.contract`).
    """
    accepted = [item for item in balances if item.contract]
    native = [item for item in balances if not item.contract]
    lines: list[str] = []
    for item in accepted:
        lines.append(
            f"   💰 {esc(format_raw(item.amount_raw, item.decimals))} "
            f"{esc(item.symbol)}"
        )
    for item in native:
        lines.append(
            f"   ⛽ {esc(format_raw(item.amount_raw, item.decimals))} "
            f"{esc(item.symbol)} <i>— монета сети, только на комиссию</i>"
        )
    return lines


def vault_text(rows: list, business: list) -> str:  # noqa: ANN001
    """Экран «наши адреса»: что помним и сколько на этом лежит."""
    lines = ["💼 <b>Наши адреса</b>", ""]
    if business:
        lines.append("<b>Учтённый доход бизнеса</b>")
        for currency, decimals, amount in business:
            # Знаковость берётся из записи, а не угадывается: иначе 5000000
            # USDT в Tron и в BSC выглядели бы одинаково, а это разные суммы.
            lines.append(f"   • {esc(format_raw(amount, decimals))} {esc(currency)}")
        lines.append("")
    if not rows:
        lines.append(
            "Пока ни одного адреса. Добавьте адрес приёма своих платежей — "
            "и баланс будет виден здесь, а не в блок-обозревателе."
        )
        return "\n".join(lines)

    for row in rows:
        mark = {"ours": "💼", "merchant": "👤", "other": "👁"}.get(row.kind, "•")
        lines.append(f"{mark} <b>{esc(row.title)}</b>")
        lines.append(f"   <code>{esc(row.address)}</code>")
        if row.balances:
            lines += balance_lines(row.balances)
        elif not row.error:
            lines.append("   💰 пусто")
        if row.error:
            lines.append(f"   ⚠️ {esc(row.error[:160])}")
    lines += [
        "",
        "<i>Принимаем USDT (в Solana — USDT и USDC): это и есть оплата. "
        "Монета сети показана отдельно — она нужна только на комиссию "
        "и в оплату не идёт.\n"
        "Балансы читаются у сети при каждом открытии экрана. "
        "Отправлять средства сервис не умеет: ключей от адресов у него нет.</i>",
    ]
    return "\n".join(lines)


def vault_card_text(row, events: list, error: str | None) -> str:  # noqa: ANN001
    """Адрес подробно: что на нём и что приходило за последний час."""
    lines = [
        f"💼 <b>{esc(row.title)}</b>",
        f"Сеть: {esc(row.network)}",
        f"Адрес: <code>{esc(row.address)}</code>",
        "",
    ]
    if row.balances:
        lines.append("<b>Сейчас на адресе</b>")
        lines += balance_lines(row.balances)
    else:
        lines.append("Баланс прочитать не удалось.")
    if row.error:
        lines.append(f"⚠️ {esc(row.error[:200])}")

    lines += ["", "<b>Переводы за последний час</b>"]
    if error:
        lines.append(f"⚠️ {esc(error[:200])}")
    elif not events:
        lines.append("Ничего не приходило.")
    else:
        for index, event in enumerate(events, start=1):
            # Сумма показывается в человеческих единицах, а не в младших:
            # иначе на одном экране баланс был бы «5.000000 USDT», а перевод,
            # из которого он взялся, — «5000000 USDT». Экран не должен
            # противоречить сам себе.
            symbol, decimals = vault_asset_of(event.contract, event.network)
            lines.append(
                f"   {index}. {esc(format_raw(event.amount_raw, decimals))} "
                f"{esc(symbol)} · блок {event.block_number}\n"
                f"      от <code>{esc(short_hash(event.from_address or '?', 16))}</code>"
            )
    return "\n".join(lines)


def vault_asset_of(contract: str, network: str = "") -> tuple[str, int]:
    """Символ и знаковость актива. Логика живёт в сервисе, здесь только вызов."""
    from invora.services.vault import asset_of

    return asset_of(contract, network)


def vault_ask_address(network: str) -> str:
    return (
        f"➕ <b>Запоминаю адрес в сети {esc(network.upper())}</b>\n\n"
        "Пришлите адрес. Он будет проверен тем же кодом, что и кошелёк "
        "мерчанта: адрес, которого не понимает воркер, в памяти бесполезен."
    )


def vault_ask_label(network: str, address: str) -> str:
    return (
        "🏷 <b>Как подписать адрес?</b>\n\n"
        f"Сеть: {esc(network.upper())}\n"
        f"Адрес: <code>{esc(address)}</code>\n\n"
        "Подпись нужна, чтобы через месяц не разбираться, что это за адрес. "
        "Например: «Приём оплат за пакеты»."
    )


def vault_ask_kind(network: str) -> str:
    return (
        f"❓ <b>Чей это адрес?</b>\n\n"
        f"Сеть: {esc(network.upper())}\n\n"
        "От ответа зависит, можно ли зачислять пришедшее в доход бизнеса: "
        "переводы на адрес мерчанта — не наш доход."
    )


def journal_text(actions: list) -> str:  # noqa: ANN001 — строки журнала
    if not actions:
        return "🕓 <b>Журнал действий</b>\n\nПусто: в пульте ещё ничего не делали."
    lines = ["🕓 <b>Журнал действий</b>", ""]
    for action in actions[:ACTIONS_ON_SCREEN]:
        meta = action.meta or {}
        target = meta.get("target") or ""
        details = meta.get("details") or ""
        line = f"• {format_moment(action.created_at)} — {esc(action.actor)}: <b>{esc(action.action)}</b>"
        if target:
            line += f" {esc(target)}"
        if details:
            line += f"\n   {esc(details)}"
        lines.append(line)
    return "\n".join(lines)
