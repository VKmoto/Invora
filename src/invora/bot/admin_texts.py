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
from invora.bot.texts import esc, short_hash
from invora.services.admin import (
    MerchantCard,
    MerchantRow,
    NetworkState,
    ServiceSummary,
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
        f"💳 Баланс: {card.balance_minor}",
    ]
    if card.ledger:
        lines.append("")
        lines.append("💳 <b>Движения баланса</b>")
        for entry in card.ledger[:3]:
            kind = getattr(entry.kind, "value", str(entry.kind))
            lines.append(
                f"   • {esc(kind)} {entry.amount_minor} — {format_moment(entry.created_at)}"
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
