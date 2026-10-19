"""Тексты админ-пульта.

Отдельно от `texts.py`, потому что это другая поверхность и другой читатель.
Тексты для мерчанта объясняют, что делать; тексты пульта — что происходит.
Смешивать их в одном модуле значит через месяц разбираться, какой из двух
абзацев про инвойсы актуален.

Правила те же, что и в мерчантском боте: экранирование приходит из `esc`,
суммы — через `money`, секреты здесь не показываются никогда.

САМ ТЕКСТ ЖИВЁТ В КАТАЛОГАХ (`i18n/ru.py`, `en.py`), как и у мерчанта,
и по той же причине: пульт — тоже интерфейс, и язык у него тот же. Здесь
остаётся то, что зависит от данных: порядок строк, значки состояния, выбор
ветки и форматирование сумм; строка берётся по ключу через `locales.t`.
"""

from __future__ import annotations

from invora.i18n import t
from invora.bot import rich
from invora.bot.texts import esc, short_hash
from invora.core.money import format_raw
from invora.core.tariffs import CURRENCY, DECIMALS
from invora.services.admin import (
    InvoiceRow,
    MerchantCard,
    MerchantRow,
    NetworkState,
    PendingDigest,
    PendingRow,
    QueueState,
    ServiceSummary,
    UnmatchedRow,
    format_moment,
)

#: Сколько строк истории показывать на экране.
ACTIONS_ON_SCREEN = 8


def admin_menu_text(summary: ServiceSummary) -> str:
    lines = [
        t("adm.menu.title"),
        "",
        t(
            "adm.menu.merchants",
            total=summary.merchants_total,
            active=summary.merchants_active,
            suspended=summary.merchants_suspended,
        ),
    ]
    # Отклонённые — отдельной строкой и только когда они есть: приписать их
    # к «приостановленным» значило бы соврать о том, что произошло (человека
    # не остановили, его не пустили), а показывать постоянный ноль — занимать
    # место ничем.
    if summary.merchants_rejected:
        lines.append(t("adm.menu.rejected", count=summary.merchants_rejected))
    lines += [
        t("adm.menu.wallets", count=summary.wallets_active),
        t(
            "adm.menu.invoices",
            pending=summary.invoices_pending,
            paid=summary.invoices_paid,
        ),
        t("adm.menu.paid", day=summary.paid_24h, week=summary.paid_7d),
    ]

    if summary.volume_24h:
        lines.append("")
        lines.append(t("adm.menu.volume_title"))
        for volume in summary.volume_24h[:6]:
            amount = format_raw(volume.amount_raw, volume.decimals)
            lines.append(
                t(
                    "adm.menu.volume_line",
                    amount=esc(amount),
                    asset=esc(volume.asset),
                    network=esc(volume.network),
                    invoices=volume.invoices,
                    short=t("common.invoice_short"),
                )
            )
    else:
        lines.append("")
        lines.append(t("adm.menu.volume_empty"))

    lines.append("")
    if summary.unmatched_open:
        lines.append(t("adm.menu.unmatched", count=summary.unmatched_open))
    else:
        lines.append(t("adm.menu.unmatched_none"))
    lines.append(
        t(
            "adm.menu.deliveries",
            pending=summary.deliveries_pending,
            failed=summary.deliveries_failed,
        )
    )

    if summary.networks:
        lines.append("")
        lines.append(t("adm.menu.cursors_title"))
        for state in summary.networks:
            lines.append(
                t(
                    "adm.menu.cursor_line",
                    network=esc(state.network),
                    cursor=state.cursor,
                    moment=format_moment(state.updated_at),
                )
            )
    else:
        lines.append("")
        lines.append(t("adm.menu.no_networks"))

    if summary.last_actions:
        lines.append("")
        lines.append(t("adm.menu.actions_title"))
        for action in summary.last_actions[:3]:
            lines.append(
                t(
                    "adm.menu.action_line",
                    action=esc(action.action),
                    target=esc(_target_of(action)),
                )
            )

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
        return t("adm.networks.none_enabled")

    lines = [t("adm.networks.title"), ""]
    for network in sorted(enabled | {state.network for state in states}):
        state = next((item for item in states if item.network == network), None)
        mark = "✅" if network in enabled else "⛔️"
        if state is None:
            # Сети ещё не читались, но это не значит, что о ней нечего сказать:
            # доступность цепи проверяется кнопкой и не зависит от курсора.
            head = heads.get(network)
            tail = ""
            if head is not None:
                tail = t("adm.networks.head_ok", head=head)
            elif network in heads:
                tail = t("adm.networks.head_failed")
            lines.append(
                t(
                    "adm.networks.no_cursor",
                    mark=mark,
                    network=esc(network),
                    tail=tail,
                )
            )
            continue
        head = heads.get(network)
        lag = ""
        if head is not None:
            lag = t("adm.networks.lag", lag=max(0, head - state.cursor))
        elif network in heads:
            lag = t("adm.networks.lag_unknown")
        lines.append(
            t(
                "adm.networks.state",
                mark=mark,
                network=esc(network),
                cursor=state.cursor,
                lag=lag,
                moment=format_moment(state.updated_at),
            )
        )
    return "\n".join(lines)


def merchants_text(rows: list[MerchantRow], *, page: int, total: int, pages: int) -> str:
    if not rows:
        return t("adm.merchants.empty")
    lines = [
        t("adm.merchants.title", total=total, page=page + 1, pages=max(1, pages)),
        "",
    ]
    for row in rows:
        status = {
            "active": "✅",
            "suspended": "⏸",
            "blocked": "⛔️",
            "rejected": "🚫",
        }.get(getattr(row.status, "value", str(row.status)), "?")
        title = row.title or f"id {row.telegram_id}"
        lines.append(
            t(
                "adm.merchants.item",
                mark=status,
                title=esc(title),
                telegram_id=row.telegram_id,
                plan=esc(row.plan),
                wallets=row.wallets,
                invoices=row.invoices,
                paid=row.paid,
            )
        )
    return "\n".join(lines)


def merchant_card_text(card: MerchantCard) -> str:
    merchant = card.merchant
    status = getattr(merchant.status, "value", str(merchant.status))
    plan = getattr(merchant.plan, "value", str(merchant.plan))
    lines = [
        t(
            "adm.merchant.title",
            title=esc(merchant.title or t("adm.merchant.unnamed")),
        ),
        t("adm.merchant.telegram", telegram_id=merchant.telegram_id),
        t("adm.merchant.state", status=esc(status), plan=esc(plan)),
        t("adm.merchant.created", moment=format_moment(merchant.created_at)),
    ]
    lines.extend(_application_block(merchant))
    lines += [
        "",
        t("adm.merchant.wallets", count=len(card.wallets)),
    ]
    for wallet in card.wallets[:6]:
        mark = "✅" if wallet.is_active else "⏸"
        lines.append(
            t(
                "adm.merchant.wallet_line",
                mark=mark,
                network=esc(wallet.network),
                asset=esc(wallet.asset),
                address=esc(short_hash(wallet.address, 14)),
            )
        )
    lines += [
        "",
        t("adm.merchant.invoices", total=card.invoices_total, paid=card.invoices_paid),
        t("adm.merchant.unmatched", count=card.unmatched_open),
        # Баланс показывается в человеческих единицах и с монетой. Голое число
        # младших единиц оператор читает как «пять миллионов» и однажды
        # начислит не ту сумму — в миллион раз больше нужной.
        t(
            "adm.merchant.balance",
            amount=format_raw(card.balance_minor, DECIMALS),
            currency=esc(CURRENCY),
        ),
    ]
    if card.ledger:
        lines.append("")
        lines.append(t("adm.merchant.ledger_title"))
        for entry in card.ledger[:3]:
            kind = getattr(entry.kind, "value", str(entry.kind))
            decimals = getattr(entry, "decimals", None) or DECIMALS
            sign = "+" if entry.amount_minor >= 0 else "−"
            lines.append(
                t(
                    "adm.merchant.ledger_line",
                    kind=esc(kind),
                    sign=sign,
                    amount=format_raw(abs(entry.amount_minor), decimals),
                    currency=esc(entry.currency),
                    moment=format_moment(entry.created_at),
                )
            )
    if card.last_actions:
        lines.append("")
        lines.append(t("adm.merchant.actions_title"))
        for action in card.last_actions[:3]:
            lines.append(
                t(
                    "adm.merchant.action_line",
                    action=esc(action.action),
                    moment=format_moment(action.created_at),
                )
            )
    return "\n".join(lines)


def pending_text(
    rows: list[PendingRow],
    *,
    page: int,
    total: int,
    pages: int,
    note: str = "",
) -> str:
    """Экран заявок на модерацию.

    Пустой список — обычное состояние, а не ошибка: экран обязан это сказать,
    иначе «ничего нет» неотличимо от «не догрузилось».

    `note` — строка о только что выполненном действии. Она нужна после отказа:
    причина вводится текстом, подтверждение приходит новой репликой, и без
    него владелец не видит, что его сообщение вообще что-то сделало.

    ЗАЯВКА ПОКАЗЫВАЕТСЯ ЗДЕСЬ ЖЕ, в обрезанном виде. Решение «кого пустить
    в сервис» принимается по ней, а не по названию бота: без заявки модерация
    была решением наугад. Обрезка — вынужденная: в очереди пять строк, а
    Telegram не принимает сообщение длиннее 4096 знаков, поэтому полный текст
    приходит отдельным уведомлением о новой заявке и виден в карточке.
    """
    if rows:
        lines = [
            t("adm.pending.title", total=total, page=page + 1, pages=max(1, pages)),
            "",
        ]
        for row in rows:
            # Название приходит от человека, то есть извне: без экранирования
            # оно сломает разметку всего экрана, а не только своей строки.
            lines.append(
                t(
                    "adm.pending.item",
                    number=row.id,
                    title=esc(row.title or t("adm.merchant.unnamed")),
                    telegram_id=row.telegram_id,
                    moment=format_moment(row.created_at),
                )
            )
            lines.extend(_pending_application(row))
        body = "\n".join(lines)
    else:
        body = t("adm.pending.empty")
    if note:
        return f"{note}\n\n{body}"
    return body


#: Сколько знаков заявки показывать в строке очереди. Числа подобраны так,
#: чтобы пять заявок с полями предельной длины уложились в одно сообщение
#: (проверяется `test_queue_fits_a_single_message`): иначе экран, по которому
#: принимают решения, перестал бы открываться ровно тогда, когда заявок много.
PENDING_WHAT_CHARS = 160
PENDING_LINK_CHARS = 70
PENDING_FLOW_CHARS = 220


def clip(value: str | None, limit: int) -> str:
    """Обрезать длинный текст для строки списка, оставив след обрезки.

    Переводы строк заменяются пробелом: в списке каждая строка заявки — одна
    строка экрана, иначе один абзац ломает разметку соседних заявок.
    """
    text = " ".join((value or "").split())
    if len(text) <= limit:
        return text
    return text[: limit - 1].rstrip() + "…"


def _pending_application(row: PendingRow) -> list[str]:
    """Строки заявки под записью в очереди: что продаёт, ссылка, поток."""
    if not (row.what or row.link or row.flow):
        return [t("adm.pending.app_empty")]
    lines: list[str] = []
    if row.what:
        lines.append(
            t("adm.pending.app_what", value=esc(clip(row.what, PENDING_WHAT_CHARS)))
        )
    if row.link:
        lines.append(
            t("adm.pending.app_link", value=esc(clip(row.link, PENDING_LINK_CHARS)))
        )
    if row.flow:
        lines.append(
            t("adm.pending.app_flow", value=esc(clip(row.flow, PENDING_FLOW_CHARS)))
        )
    return lines


def _application_block(merchant) -> list[str]:  # noqa: ANN001 — запись мерчанта
    """Заявка в карточке мерчанта: что он о себе рассказал при подключении.

    Здесь она ЦЕЛИКОМ, без обрезки: карточка открывается ради одного человека,
    и владелец сверяет по ней реальный поток с обещанным — в том числе через
    месяц после одобрения. Обрезка живёт в очереди, где строк несколько.
    """
    what = merchant.application_what or ""
    link = merchant.application_link or ""
    flow = merchant.application_flow or ""
    reason = merchant.application_reject_reason or ""
    if not (what or link or flow):
        return [t("adm.app.empty")]
    lines = [t("adm.app.title", moment=format_moment(merchant.application_at))]
    if what:
        lines.append(t("adm.app.what", value=esc(what)))
    if link:
        lines.append(t("adm.app.link", value=esc(link)))
    if flow:
        lines.append(t("adm.app.flow", value=esc(flow)))
    if reason:
        lines.append(t("adm.app.rejected", reason=esc(reason)))
    return lines


def application_notice(merchant, *, updated: bool) -> rich.RichContent:  # noqa: ANN001
    """Уведомление владельцу о новой или обновлённой заявке — rich-сообщение.

    Заявка в сообщении целиком — по той же причине, по которой она вообще
    появилась: владелец решает по ней, а не по названию бота. Поля идут
    ТАБЛИЦЕЙ: три пары «подпись — значение» глазами читаются как карточка,
    а в тексте это была бы простыня с эмодзи вместо столбцов. Кнопка «в
    очередь» прилагается: сообщение говорит «что», кнопка отвечает «где».
    """
    title = (
        t("adm.notice.application_updated_title")
        if updated
        else t("adm.notice.application_title")
    )
    return rich.message(
        rich.heading(title, size=3),
        rich.paragraph(
            rich.from_html(
                t(
                    "adm.notice.from",
                    title=esc(merchant.title or t("adm.merchant.unnamed")),
                    telegram_id=merchant.telegram_id,
                )
            )
        ),
        rich.table(
            [
                (t("adm.notice.field_what"), esc(merchant.application_what or "—")),
                (t("adm.notice.field_link"), esc(merchant.application_link or "—")),
                (t("adm.notice.field_flow"), esc(merchant.application_flow or "—")),
            ],
            headers=None,
            compact=True,
        ),
    )


def new_merchant_notice(merchant) -> rich.RichContent:  # noqa: ANN001 — запись мерчанта
    """Уведомление «пришёл новый человек».

    Отправляется ОДИН раз — при создании записи, то есть по первому /start.
    Заявки может ещё не быть, и это честно сказано: владелец узнаёт, что
    кто-то пришёл, а не что есть что проверять. Заполненная заявка придёт
    отдельным уведомлением со своим текстом.

    Текст каталога режется на абзацы по пустой строке: заголовок, строка
    о человеке и подсказка живут отдельными блоками, а не склеенной
    простынёй с `\n\n` внутри.
    """
    text = t(
        "adm.notice.new_merchant",
        title=esc(merchant.title or t("adm.merchant.unnamed")),
        telegram_id=merchant.telegram_id,
    )
    return rich.message(*rich.blocks_from_text(text))


def pending_digest(digest: PendingDigest) -> rich.RichContent:
    """Утренняя сводка очереди — rich-сообщение.

    Числа разделены намеренно: «с заполненной заявкой» — это работа, которую
    можно сделать сейчас, «открыли и не заполнили» — люди, которым можно
    написать (кнопка в карточке). Одно общее число заставляло бы каждый раз
    выяснять, что именно ждёт.
    """
    blocks: list[object] = [rich.heading_text(t("adm.digest.title"), size=3)]
    blocks.append(
        rich.paragraph_html(t("adm.digest.submitted", count=digest.submitted))
    )
    if digest.started:
        blocks.append(
            rich.paragraph_html(t("adm.digest.started", count=digest.started))
        )
    if digest.oldest is not None:
        blocks.append(
            rich.paragraph_html(
                t("adm.digest.oldest", moment=format_moment(digest.oldest))
            )
        )
    blocks.append(rich.paragraph_html(t("adm.digest.hint")))
    return rich.message(*blocks)


def write_prompt_text(merchant) -> str:  # noqa: ANN001 — запись мерчанта
    """Приглашение написать мерчанту: кому именно и что произойдёт.

    Идентификатор обязателен по той же причине, что и в поддержке: имена
    совпадают, а номер — нет, и письмо не должно уйти «однофамильцу».
    """
    return t(
        "adm.write.prompt",
        title=esc(merchant.title or t("adm.merchant.unnamed")),
        telegram_id=merchant.telegram_id,
    )


def reject_prompt_text(row: PendingRow) -> str:
    """Почему спрашиваем причину, а не отклоняем сразу.

    Отказ без причины мерчант прочитает как «непонятно что», а журнал — как
    «доступ закрыли и не записали почему». Причина нужна обоим, поэтому она
    здесь обязательна, а не «если есть».
    """
    return t(
        "adm.pending.ask_reason",
        title=esc(row.title or t("adm.merchant.unnamed")),
        telegram_id=row.telegram_id,
    )


def confirm_status_text(row: MerchantRow, *, target: str) -> str:
    """Подтверждение опасного действия: что именно произойдёт.

    Текст называется «что произойдёт», а не «вы уверены?»: второе ничего
    не сообщает и приучило людей нажимать «да» не читая.
    """
    title = row.title or f"id {row.telegram_id}"
    if target == "suspended":
        consequence = t("adm.confirm.suspend_consequence")
        question = t("adm.confirm.suspend_question")
    else:
        consequence = t("adm.confirm.resume_consequence")
        question = t("adm.confirm.resume_question")
    return t(
        "adm.confirm.body",
        question=question,
        title=esc(title),
        telegram_id=row.telegram_id,
        consequence=consequence,
    )


def invoices_text(
    rows: list[InvoiceRow], *, page: int, total: int, pages: int
) -> str:
    if not rows:
        return t("adm.invoices.empty")
    lines = [
        t("adm.invoices.title", total=total, page=page + 1, pages=max(1, pages)),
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
            t(
                "adm.invoices.item",
                mark=mark,
                invoice=esc(row.public_id),
                amount=format_raw(row.amount_raw, row.decimals),
                asset=esc(row.asset),
                network=esc(row.network),
                owner=esc(owner),
                received=format_raw(row.received_raw, row.decimals),
                status=esc(row.status),
                moment=format_moment(row.created_at),
            )
        )
    return "\n".join(lines)


def unmatched_text(
    rows: list[UnmatchedRow], *, page: int, total: int, pages: int
) -> str:
    if not rows:
        return t("adm.unmatched.empty")
    lines = [
        t("adm.unmatched.title", total=total, page=page + 1, pages=max(1, pages)),
        "",
        t("adm.unmatched.intro"),
        "",
    ]
    for row in rows:
        owner = row.merchant_title or f"id {row.merchant_telegram_id}"
        line = t(
            "adm.unmatched.item",
            number=row.id,
            amount=format_raw(row.amount_raw, row.decimals),
            asset=esc(row.asset),
            network=esc(row.network),
            owner=esc(owner),
            moment=format_moment(row.created_at),
        )
        if row.comment:
            # Подсказка плательщика — первое, на что здесь смотрят.
            line += t("adm.unmatched.comment", comment=esc(row.comment))
        lines.append(line)
    return "\n".join(lines)


def unmatched_card_text(row: UnmatchedRow, *, pending: bool) -> str:
    lines = [
        t("adm.unmatched.card_title", number=row.id),
        "",
        t(
            "adm.unmatched.merchant",
            title=esc(row.merchant_title or f"id {row.merchant_telegram_id}"),
        ),
        t(
            "adm.unmatched.amount",
            amount=format_raw(row.amount_raw, row.decimals),
            asset=esc(row.asset),
            network=esc(row.network),
        ),
        t("adm.unmatched.from", address=esc(row.from_address)),
        t(
            "adm.unmatched.tx",
            tx=esc(short_hash(row.tx_hash, 20)),
            block=row.block_number,
        ),
        t("adm.unmatched.when", moment=format_moment(row.created_at)),
    ]
    if row.comment:
        lines += ["", t("adm.unmatched.payer_wrote", comment=esc(row.comment))]
    if pending:
        lines += [
            "",
            t("adm.unmatched.bind_hint"),
        ]
    return "\n".join(lines)


def queue_text(state: QueueState) -> str:
    lines = [
        t("adm.queue.title"),
        "",
        t("adm.queue.pending", count=state.pending),
        t("adm.queue.delivered", count=state.delivered),
        t("adm.queue.failed", count=state.failed),
    ]
    if state.oldest_pending_at:
        lines.append(
            t("adm.queue.oldest", moment=format_moment(state.oldest_pending_at))
        )
    if state.failed_recent:
        lines += ["", t("adm.queue.errors_title")]
        for item in state.failed_recent:
            owner = item.merchant_title or f"id {item.merchant_id}"
            reason = item.error or (
                t("adm.queue.status_code", code=item.status_code)
                if item.status_code
                else t("adm.queue.no_reason")
            )
            lines.append(
                t(
                    "adm.queue.error_line",
                    event=esc(item.event_type),
                    owner=esc(owner),
                    attempt=item.attempt,
                    reason=esc(reason[:120]),
                )
            )
    elif state.failed == 0:
        lines += ["", t("adm.queue.no_errors")]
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
            t(
                "adm.vault.accepted_note",
                amount=esc(format_raw(item.amount_raw, item.decimals)),
                symbol=esc(item.symbol),
            )
        )
    for item in native:
        lines.append(
            t(
                "adm.vault.native_note",
                amount=esc(format_raw(item.amount_raw, item.decimals)),
                symbol=esc(item.symbol),
            )
        )
    return lines


def vault_text(rows: list, business: list) -> str:  # noqa: ANN001
    """Экран «наши адреса»: что помним и сколько на этом лежит."""
    lines = [t("adm.vault.title"), ""]
    if business:
        lines.append(t("adm.vault.business_title"))
        for currency, decimals, amount in business:
            # Знаковость берётся из записи, а не угадывается: иначе 5000000
            # USDT в Tron и в BSC выглядели бы одинаково, а это разные суммы.
            lines.append(
                t(
                    "adm.vault.business_line",
                    amount=esc(format_raw(amount, decimals)),
                    currency=esc(currency),
                )
            )
        lines.append("")
    if not rows:
        lines.append(t("adm.vault.empty"))
        return "\n".join(lines)

    for row in rows:
        mark = {"ours": "💼", "merchant": "👤", "other": "👁"}.get(row.kind, "•")
        lines.append(t("adm.vault.row_title", mark=mark, title=esc(row.title)))
        lines.append(t("adm.vault.row_address", address=esc(row.address)))
        if row.balances:
            lines += balance_lines(row.balances)
        elif not row.error:
            lines.append(t("adm.vault.row_empty"))
        if row.error:
            lines.append(f"   ⚠️ {esc(row.error[:160])}")
    lines += [
        "",
        t("adm.vault.footer"),
    ]
    return "\n".join(lines)


def vault_card_text(row, events: list, error: str | None) -> str:  # noqa: ANN001
    """Адрес подробно: что на нём и что приходило за последний час."""
    lines = [
        t("adm.vault.card_title", title=esc(row.title)),
        t("adm.vault.card_network", network=esc(row.network)),
        t("adm.vault.card_address", address=esc(row.address)),
        "",
    ]
    if row.balances:
        lines.append(t("adm.vault.card_balance_title"))
        lines += balance_lines(row.balances)
    else:
        lines.append(t("adm.vault.card_balance_failed"))
    if row.error:
        lines.append(f"⚠️ {esc(row.error[:200])}")

    lines += ["", t("adm.vault.card_transfers_title")]
    if error:
        lines.append(f"⚠️ {esc(error[:200])}")
    elif not events:
        lines.append(t("adm.vault.card_no_transfers"))
    else:
        for index, event in enumerate(events, start=1):
            # Сумма показывается в человеческих единицах, а не в младших:
            # иначе на одном экране баланс был бы «5.000000 USDT», а перевод,
            # из которого он взялся, — «5000000 USDT». Экран не должен
            # противоречить сам себе.
            symbol, decimals = vault_asset_of(event.contract, event.network)
            lines.append(
                t(
                    "adm.vault.card_transfer_line",
                    index=index,
                    amount=esc(format_raw(event.amount_raw, decimals)),
                    symbol=esc(symbol),
                    block=event.block_number,
                    address=esc(short_hash(event.from_address or "?", 16)),
                )
            )
    return "\n".join(lines)


def vault_asset_of(contract: str, network: str = "") -> tuple[str, int]:
    """Символ и знаковость актива. Логика живёт в сервисе, здесь только вызов."""
    from invora.services.vault import asset_of

    return asset_of(contract, network)


def vault_ask_address(network: str) -> str:
    return t("adm.vault.ask_address", network=esc(network.upper()))


def vault_ask_label(network: str, address: str) -> str:
    return t(
        "adm.vault.ask_label",
        network=esc(network.upper()),
        address=esc(address),
    )


def vault_ask_kind(network: str) -> str:
    return t("adm.vault.ask_kind", network=esc(network.upper()))


def journal_text(actions: list) -> str:  # noqa: ANN001 — строки журнала
    if not actions:
        return t("adm.journal.empty")
    lines = [t("adm.journal.title"), ""]
    for action in actions[:ACTIONS_ON_SCREEN]:
        meta = action.meta or {}
        target = meta.get("target") or ""
        details = meta.get("details") or ""
        line = t(
            "adm.journal.line",
            moment=format_moment(action.created_at),
            actor=esc(action.actor),
            action=esc(action.action),
        )
        if target:
            line += f" {esc(target)}"
        if details:
            line += f"\n   {esc(details)}"
        lines.append(line)
    return "\n".join(lines)
