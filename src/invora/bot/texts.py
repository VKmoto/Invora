"""Тексты сообщений бота.

Функции чистые: на вход данные, на выход строка. Это позволяет проверять
форматирование тестами, не поднимая Telegram.

САМ ТЕКСТ ЖИВЁТ В КАТАЛОГАХ (`i18n/ru.py`, `en.py`), а не здесь.
Здесь остаётся то, что зависит от данных: порядок строк, склонения, числа,
форматирование сумм и выбор ветки. Строка берётся по ключу через `locales.t`,
поэтому язык меняется без правки этой логики.

Все значения, пришедшие от пользователя (адрес, URL, название), обязательно
экранируются: сообщения отправляются с `parse_mode=HTML`, и неэкранированный
адрес с символами `<` или `&` ломает отправку целиком.
"""

from __future__ import annotations

from datetime import datetime
from html import escape

from invora.bot import rich
from invora.i18n import package_title, t
from invora.chains.base import NATIVE_CONTRACT
from invora.core.assets import NATIVE_DECIMALS, NATIVE_SYMBOLS
from invora.core.moments import format_moment
from invora.core.money import format_raw
from invora.core.tariffs import CURRENCY, format_amount, format_price
from invora.db.models import (
    ApiKey,
    Invoice,
    Merchant,
    MerchantStatus,
    UnmatchedTransfer,
    Wallet,
)
from invora.db.models import utcnow
from invora.services.merchants import Application, MerchantStats, application_of

#: Значок состояния перевода. Откат помечен отдельно и заметно: платёж,
#: исчезнувший из цепи, — это отозванный товар, и узнать о нём надо сразу.
#: Значки одинаковы во всех языках: это символы, а не слова.
TRANSFER_MARKS = {
    "detected": "⏳",
    "confirming": "🔄",
    "confirmed": "✅",
    "reorged": "⚠️",
}


def esc(value: object) -> str:
    """Экранировать значение для HTML-сообщения.

    `quote=False` сознательно: кавычки опасны только внутри атрибутов тега,
    а мы их из пользовательских данных не строим. Экранирования `<`, `>` и `&`
    достаточно, чтобы пользователь не смог вставить свой тег.
    """
    return escape(str(value), quote=False)


def short_hash(value: str, keep: int = 10) -> str:
    if len(value) <= keep:
        return value
    return f"{value[:keep]}…"


def money(raw: int, decimals: int) -> str:
    return format_raw(raw, decimals)


def status_label(status: str) -> str:
    """Название состояния счёта на текущем языке."""
    return t(f"status.{status}")


def status_hint(status: str) -> str:
    """Что делать по этому состоянию. Подсказка адресована мерчанту: он
    перескажет её клиенту своими словами."""
    return t(f"hint.{status}")


def welcome(merchant: Merchant, *, created: bool) -> str:
    if created:
        return t("welcome.new")
    return t("welcome.back", title=esc(merchant.title or t("common.merchant")))


def main_menu_summary(stats: MerchantStats) -> str:
    lines = [t("main.title")]
    lines.append(t("main.invoices_total", count=stats.invoices_total))
    lines.append(t("main.paid", count=stats.by_status.get("paid", 0)))
    lines.append(t("main.pending", count=stats.by_status.get("pending", 0)))
    lines.append(t("main.wallets", count=stats.wallets_active))
    lines.append(t("main.keys", count=stats.api_keys_active))
    lines.append(
        t("main.webhook_on") if stats.webhook_configured else t("main.webhook_off")
    )
    if stats.stars_net:
        lines.append(t("main.stars", count=stats.stars_net))
    if stats.unmatched_open:
        lines.append(t("main.unmatched", count=stats.unmatched_open))
    if not stats.wallets_active:
        lines.append(t("main.start_hint"))
    return "\n".join(lines)


def help_screen(*, bot_username: str | None = None) -> rich.RichContent:
    """Экран «Как это работает» — rich-версия.

    ЧТО ДАЁТ. Тот же текст, но с настоящими заголовками: раньше «Порядок
    подключения» и «Важно про сумму» были жирной строкой внутри текста, и
    на длинном экране их не было видно при прокрутке. Разметка (`<b>`,
    `<code>`) переводится в куски rich-текста, а не выбрасывается: код
    в ответе API — это код, его читают глазами.

    ПОЧЕМУ НЕ СВОРАЧИВАЕМ ПОДРОБНОСТИ. Блок `details` умеет прятать текст,
    и соблазн убрать туда «Как проверить подпись» есть. Но именно эта часть
    нужна человеку, который пишет обработчик, — прятать её значит заставлять
    искать. Сворачивать имеет смысл справочник, а не инструкцию.
    """
    blocks: list[object] = [
        rich.heading_text(t("help.title"), size=2),
        rich.paragraph_html(t("help.intro")),
        rich.heading_text(t("help.order_title"), size=3),
        rich.paragraph_html(t("help.step1")),
        rich.paragraph_html(t("help.step2")),
        rich.paragraph_html(t("help.step3")),
        rich.paragraph_html(t("help.step4")),
        rich.heading_text(t("help.amount_title"), size=3),
        rich.paragraph_html(t("help.amount_body")),
        rich.heading_text(t("help.events_title"), size=3),
        rich.paragraph_html(t("help.event_confirmed")),
        rich.paragraph_html(t("help.event_reverted")),
        rich.paragraph_html(t("help.event_expired")),
        rich.paragraph_html(t("help.note")),
    ]
    if bot_username:
        blocks.append(rich.paragraph_html(t("help.docs")))
    return rich.message(*blocks)


def application_fields(application: Application) -> list[str]:
    """Три поля заявки в одном виде — и в пульте, и в боте мерчанта.

    Пустое поле показывается словами «не заполнено», а не пустотой: пустая
    строка после двоеточия читается как «об этом нечего сказать», а человеку
    надо видеть, ЧТО ещё не заполнено.
    """
    empty = t("app.empty")

    def value(raw: str) -> str:
        return esc(raw) if raw.strip() else empty

    return [
        t("app.line.what", value=value(application.what)),
        t("app.line.link", value=value(application.link)),
        t("app.line.flow", value=value(application.flow)),
    ]


def application_text(
    application: Application,
    *,
    submitted_at: datetime | None = None,
    rejected_reason: str | None = None,
) -> str:
    """Экран заявки мерчанта.

    `rejected_reason` — не «причина», а признак экрана: `None` означает
    «заявка ждёт решения», строка (даже пустая) — «заявку отклонили».
    Пустая строка — это отказ без причины, и экран говорит об этом прямо,
    а не оставляет пустое место, которое читается как недогрузка.
    """
    lines: list[str] = []
    if rejected_reason is not None:
        lines.append(t("app.rejected_title"))
        if rejected_reason.strip():
            lines.append(t("app.rejected_reason", reason=esc(rejected_reason)))
        else:
            lines.append(t("app.rejected_no_reason"))
        lines.append(t("app.rejected_hint"))
        lines.append("")
    lines.append(t("app.title"))
    lines.append("")
    lines.extend(application_fields(application))
    if submitted_at is not None:
        lines.append("")
        lines.append(t("app.submitted_at", moment=format_moment(submitted_at)))
    lines.append("")
    lines.append(t("app.hint"))
    return "\n".join(lines)


def application_gate_text(merchant: Merchant) -> str:
    """Что видит мерчант, пока доступ не открыт.

    Два разных состояния — «ждём решения» и «отклонили» — и два разных
    ответа. Показывать отклонённому «заявка на проверке» значило бы врать:
    решение уже принято, и человек ждёт ответа, которого не будет.
    """
    application = application_of(merchant)
    if merchant.status is MerchantStatus.REJECTED:
        return application_text(
            application,
            submitted_at=merchant.application_at,
            rejected_reason=merchant.application_reject_reason or "",
        )
    lines = [t("alert.pending")]
    lines.append("")
    if application.complete:
        lines.extend(application_fields(application))
        lines.append("")
        lines.append(t("app.hint"))
    else:
        lines.append(t("app.intro"))
    return "\n".join(lines)


def wallets_text(wallets: list[Wallet]) -> str:
    if not wallets:
        return t("wallets.empty")
    lines = [t("wallets.title")]
    for index, wallet in enumerate(wallets, start=1):
        lines.append(
            t(
                "wallets.item",
                index=index,
                network=esc(wallet.network.upper()),
                asset=esc(wallet.asset),
                address=esc(wallet.address_norm),
            )
        )
        if wallet.address != wallet.address_norm:
            lines.append(t("wallets.original_form", address=esc(wallet.address)))
        mode = (
            t("wallets.mode_amount")
            if wallet.mode.value == "amount"
            else t("wallets.mode_hd")
        )
        lines.append(t("wallets.attribution", mode=mode))
    lines.append(t("wallets.footer"))
    return "\n".join(lines)


def wallet_added_text(wallet: Wallet) -> str:
    lines = [
        t("wallet.added_title"),
        t("wallet.field_network", network=esc(wallet.network.upper())),
        t("wallet.field_asset", asset=esc(wallet.asset)),
        t("wallet.field_address", address=esc(wallet.address_norm)),
    ]
    if wallet.address != wallet.address_norm:
        lines.append(t("wallet.canonical_note", address=esc(wallet.address)))
    lines.append(t("wallet.next_step"))
    return "\n".join(lines)


def keys_text(keys: list[ApiKey]) -> str:
    if not keys:
        return t("keys.empty")
    lines = [t("keys.title")]
    for index, key in enumerate(keys, start=1):
        state = t("keys.state_revoked") if key.revoked_at else t("keys.state_active")
        used = (
            key.last_used_at.strftime("%d.%m.%Y %H:%M")
            if key.last_used_at
            else t("keys.used_never")
        )
        lines.append(
            t(
                "keys.item",
                index=index,
                prefix=esc(key.prefix),
                state=state,
                created=key.created_at.strftime("%d.%m.%Y"),
                used=used,
            )
        )
        if key.label:
            lines.append(t("keys.label", label=esc(key.label)))
    lines.append(t("keys.footer"))
    return "\n".join(lines)


def key_issued_text(full_key: str) -> str:
    return (
        t("key.issued_title")
        + f"<code>{esc(full_key)}</code>\n\n"
        + t("key.copy_now")
        + "\n"
        + t("key.request", key=esc(full_key))
    )


def webhook_text(
    merchant: Merchant,
    *,
    secret: str | None,
    delivered: int = 0,
    failed: int = 0,
    broken: bool = False,
) -> str:
    """Экран вебхука.

    `broken` — секрет лежит в базе, но прочитать его нельзя: ключ шифрования
    сменился. Это не косметика: подписывать события нечем, и доставки в это
    время НЕ уходят. Поэтому предупреждение стоит прямо на экране, рядом
    с секретом, а не только всплывает ответом на нажатие: ответ исчезает
    через пару секунд, а сломанный вебхук остаётся.
    """
    lines = [t("webhook.title")]
    if merchant.webhook_url:
        lines.append(t("webhook.url", url=esc(merchant.webhook_url)))
    else:
        lines.append(t("webhook.url_missing"))

    if secret:
        lines.append(t("webhook.secret", secret=esc(secret)))
    elif merchant.webhook_secret_enc:
        lines.append(t("webhook.secret_set"))
    else:
        lines.append(t("webhook.secret_missing"))
    if broken:
        lines.append(t("webhook.secret_broken"))

    if merchant.webhook_url:
        lines.append(t("webhook.check"))
    if failed:
        lines.append(t("webhook.failed", failed=failed))
    if delivered:
        # Показывается ВМЕСТЕ с провалами, а не вместо них: «доставлено 120»
        # без числа провалов читается как «всё в порядке», даже когда это
        # не так. По той же причине число не прячется, когда провалов нет:
        # пустой экран не отличить от «вебхук выключен».
        lines.append(t("webhook.delivered", delivered=delivered))
    return "\n".join(lines)


def stats_text(stats: MerchantStats) -> str:
    lines = [t("stats.title")]
    lines.append(t("stats.total", count=stats.invoices_total))
    for status in ("pending", "partial", "confirming", "paid", "expired", "cancelled"):
        lines.append(
            t(
                "stats.by_status",
                label=status_label(status),
                count=stats.by_status.get(status, 0),
            )
        )
    lines.append(t("stats.paid_7d", count=stats.paid_last_7_days))

    if stats.volumes:
        lines.append(t("stats.volumes_title"))
        for line in stats.volumes:
            lines.append(
                t(
                    "stats.volume_line",
                    network=esc(line.network.upper()),
                    asset=esc(line.asset),
                    amount=money(line.received_raw, line.decimals),
                    invoices=line.invoices,
                    short=t("common.invoice_short"),
                )
            )
    else:
        lines.append(t("stats.no_payments"))

    if stats.stars_payments or stats.stars_refunded:
        lines.append(t("stats.stars_title"))
        lines.append(
            t(
                "stats.stars_received",
                stars=stats.stars_net,
                payments=stats.stars_payments,
            )
        )
        if stats.stars_refunded:
            lines.append(t("stats.stars_refunded", stars=stats.stars_refunded))

    lines.append(t("stats.wallets", count=stats.wallets_active))
    lines.append(t("stats.keys", count=stats.api_keys_active))
    lines.append(t("stats.unmatched", count=stats.unmatched_open))
    return "\n".join(lines)


def unmatched_text(
    transfers: list[UnmatchedTransfer], wallets_by_id: dict[int, Wallet]
) -> str:
    if not transfers:
        return t("unmatched.empty")
    lines = [t("unmatched.title"), t("unmatched.intro")]
    for transfer in transfers:
        wallet = wallets_by_id.get(transfer.wallet_id)
        asset = wallet.asset if wallet else "?"
        decimals = 6
        header = f"<b>#{transfer.id}</b>"
        if transfer.contract == NATIVE_CONTRACT:
            # Монета сети, а не токен. Показать её как актив кошелька значило бы
            # соврать: мерчант прочитал бы «1.006897 USDT» там, где пришло
            # 1.006897 TRX, и решил бы, что платёж дошёл.
            symbol = NATIVE_SYMBOLS.get(transfer.network) or t("common.native_coin")
            native_decimals = NATIVE_DECIMALS.get(transfer.network, 6)
            lines.append(
                t(
                    "unmatched.native",
                    header=header,
                    amount=money(transfer.amount_raw, native_decimals),
                    asset=esc(symbol),
                    from_address=esc(short_hash(transfer.from_address, 12)),
                    tx=esc(short_hash(transfer.tx_hash, 16)),
                    block=transfer.block_number,
                )
            )
            continue
        lines.append(
            t(
                "unmatched.item",
                header=header,
                amount=money(transfer.amount_raw, decimals),
                asset=esc(asset),
                from_address=esc(short_hash(transfer.from_address, 12)),
                tx=esc(short_hash(transfer.tx_hash, 16)),
                block=transfer.block_number,
            )
        )
        # Комментарий плательщика — лучшая подсказка при ручной привязке:
        # номер заказа, написанный им самим, надёжнее любых догадок по сумме.
        if getattr(transfer, "comment", None):
            lines.append(t("unmatched.comment", comment=esc(transfer.comment)))
    return "\n".join(lines)


def unmatched_bound_text(transfer: UnmatchedTransfer, invoice: Invoice, kind: str) -> str:
    known = {"paid", "overpaid", "partial", "none"}
    result = t(f"bound.kind_{kind}") if kind in known else kind
    return (
        t("bound.title")
        + t("bound.line", number=transfer.id, invoice=esc(invoice.public_id))
        + t(
            "bound.received",
            received=money(invoice.received_raw, invoice.decimals),
            amount=money(invoice.amount_raw, invoice.decimals),
            asset=esc(invoice.asset),
        )
        + t("bound.result", result=result)
    )


def recent_payments_text(rows: list[tuple]) -> str:
    if not rows:
        return t("payments.empty_recent")
    lines = [t("payments.recent_title")]
    for invoice, amount_raw, tx_hash in rows:
        lines.append(
            t(
                "payments.recent_item",
                amount=money(amount_raw, invoice.decimals),
                asset=esc(invoice.asset),
                invoice=esc(short_hash(invoice.public_id, 12)),
                tx=esc(short_hash(tx_hash, 16)),
            )
        )
    return "\n".join(lines)


def payments_text(rows: list[tuple], *, page: int, pages: int, total: int) -> str:
    """Список зачислений с листанием.

    Пустой список и отсутствие страниц — разные вещи, поэтому общее число
    показывается всегда: иначе непонятно, платежей правда нет или их
    не видно из-за листания.
    """
    if not total:
        return t("payments.empty")
    lines = [
        t("payments.title", total=total, page=page + 1, pages=max(1, pages)),
        "",
    ]
    for invoice, transfer in rows:
        status = getattr(transfer.status, "value", str(transfer.status))
        mark = TRANSFER_MARKS.get(status, "•")
        stamp = ""
        if invoice.paid_at:
            stamp = " · " + invoice.paid_at.strftime("%d.%m %H:%M")
        lines.append(
            t(
                "payments.item",
                mark=mark,
                amount=money(transfer.amount_raw, invoice.decimals),
                asset=esc(invoice.asset),
                stamp=stamp,
                invoice=esc(invoice.public_id),
                tx=esc(short_hash(transfer.tx_hash, 12)),
            )
        )
    if any(
        getattr(transfer.status, "value", "") == "reorged" for _inv, transfer in rows
    ):
        lines += ["", t("payments.reorg_warning")]
    return "\n".join(lines)


def invoice_card_text(card, *, now: datetime | None = None) -> str:  # noqa: ANN001
    """Карточка счёта: всё, что нужно, чтобы ответить «что с ним?».

    Сумма показывается ровно та, которую должен отправить клиент, вместе
    с адресом: без этого мерчанту нечего переслать покупателю, и он идёт
    читать логи своего бота.
    """
    invoice = card.invoice
    current = now or utcnow()
    status = invoice.status.value
    lines = [
        t("card.title", number=esc(invoice.public_id)),
        "",
        t(
            "card.status",
            status=esc(status_label(status)),
            hint=esc(status_hint(status)),
        ),
        t(
            "card.amount",
            amount=money(invoice.amount_raw, invoice.decimals),
            asset=esc(invoice.asset),
            network=esc(invoice.network),
        ),
    ]
    if invoice.received_raw:
        overpaid = (
            t(
                "card.overpaid",
                amount=money(invoice.overpaid_raw, invoice.decimals),
            )
            if invoice.overpaid_raw
            else ""
        )
        lines.append(
            t(
                "card.received",
                received=money(invoice.received_raw, invoice.decimals),
            )
            + overpaid
        )
    if card.wallet is not None:
        lines.append(t("card.address", address=esc(card.wallet.address_norm)))

    if status in ("pending", "partial"):
        left = invoice.expires_at - current
        minutes = int(left.total_seconds() // 60)
        if minutes > 0:
            lines.append(t("card.time_left", minutes=minutes))
        else:
            lines.append(t("card.expired"))
        if card.transactions:
            # Перевод уже виден, а состояние ещё не сменилось: показываем это
            # прямо, чтобы карточка не противоречила сама себе. Мерчант должен
            # понимать, что деньги на подходе, даже если статус отстал.
            lines.append(
                t(
                    "card.transfer_found",
                    confirmations=card.confirmations,
                    required=invoice.confirmations_required,
                )
            )
    if status == "confirming":
        lines.append(
            t(
                "card.confirmations",
                confirmations=card.confirmations,
                required=invoice.confirmations_required,
            )
        )
    if invoice.paid_at:
        lines.append(
            t("card.paid_at", stamp=invoice.paid_at.strftime("%d.%m %H:%M UTC"))
        )

    if card.transactions:
        lines += ["", t("card.transfers_title")]
        for item in card.transactions:
            lines.append(
                t(
                    "card.transfer_line",
                    amount=money(item.amount_raw, invoice.decimals),
                    asset=esc(invoice.asset),
                    tx=esc(short_hash(item.tx_hash, 16)),
                    confirmations=item.confirmations,
                )
            )
    else:
        lines += ["", t("card.no_transfers")]
    return "\n".join(lines)


def invoice_cancel_ask_text(card) -> str:  # noqa: ANN001
    """Подтверждение отмены: что именно произойдёт.

    В подтверждении написано не «вы уверены?», а последствия — так же, как
    в опасных действиях админ-пульта. И отдельно сказано, чего отмена
    НЕ делает: деньги, если они уже в пути, она не вернёт.
    """
    invoice = card.invoice
    return (
        t("cancel.title", number=esc(invoice.public_id))
        + t(
            "cancel.amount",
            amount=money(invoice.amount_raw, invoice.decimals),
            asset=esc(invoice.asset),
            network=esc(invoice.network),
        )
        + t("cancel.consequences")
    )


def new_invoice_amount_text(wallet, *, left: int) -> str:  # noqa: ANN001 — кошелёк мерчанта
    """Попросить сумму для счёта, выставленного вручную.

    Сказано три вещи, которых иначе не узнать: сколько ручных счетов осталось,
    что счёт НАСТОЯЩИЙ (попадёт в статистику и в бесплатный лимит) и что
    запятая в сумме допустима — её пишут по-русски, и отказ из-за неё выглядел
    бы поломкой. В английском каталоге про запятую не сказано: там её не пишут.
    """
    return (
        t("new_invoice.title")
        + t(
            "new_invoice.fields",
            network=esc(wallet.network.upper()),
            asset=esc(wallet.asset),
        )
        + t("new_invoice.left", left=left)
        + t("new_invoice.ask")
        + t("new_invoice.note")
    )


def manual_invoices_exhausted_text(*, limit: int) -> str:
    """Ручные счета кончились: объяснить, что делать дальше.

    Отказ без выхода читается как поломка, поэтому названы оба пути: API
    (он не ограничен) и просьба к владельцу сервиса поднять предел.
    """
    return t("manual.exhausted", limit=limit)


def stars_rejected_text(reason: str) -> str:
    """Telegram отклонил счёт на звёзды: назвать причину и что проверить.

    ЗАЧЕМ ОТДЕЛЬНЫЙ ТЕКСТ. Счёт выставляет сам Telegram, и отказ означает
    настройку бота, а не сбой сервиса. Владелец читает чат, а не журнал
    хостинга: «внутренняя ошибка» не подсказывает, что чинить, и разбор
    превращается в переписку — так и было при первой живой оплате звёздами.
    """
    return t("stars.rejected", reason=esc(reason))


def topup_network_ask_text(package) -> str:  # noqa: ANN001 — Package из core.tariffs
    """Спросить сеть для оплаты пакета.

    Спрашиваем, когда наши адреса приёма есть в нескольких сетях: счёт
    выставляется в ОДНОЙ, и выбрать её за покупателя значит однажды выставить
    счёт в сети, которой у него нет. Отдельно сказано, что сеть важна:
    перевод из другой сети по этому счёту не зачтётся.
    """
    return t(
        "topup.ask_network",
        title=esc(package_title(package.id, package.title)),
        price=format_price(package.price_minor),
        currency=esc(CURRENCY),
        invoices=package.invoices,
    )


def tariff_screen(state, movements: list, *, packages) -> rich.RichContent:  # noqa: ANN001
    """Экран «Тариф и баланс» — rich-версия: цены таблицей, а не строками.

    ЧТО ДАЁТ. Пакеты — это таблица по своей природе: три строки, четыре
    колонки, и сравнивают их глазами по столбцу. В текстовой версии каждый
    пакет занимал две строки («Старт: 500 инвойсов — 5 USDT» и «это 0.01
    USDT за инвойс»), и сравнить 0.01 / 0.0075 / 0.005 можно было только
    перечитывая. Теперь это столбец «за инвойс».

    Остальное — те же строки каталога, переведённые в абзацы: заголовок,
    тариф, бесплатные, баланс, причина блокировки, движения, сноска.
    """
    blocks: list[object] = [
        rich.heading_text(t("tariff.title"), size=2),
        rich.paragraph_html(t("tariff.plan", plan=esc(state.plan))),
        rich.paragraph_html(
            t("tariff.free", left=state.free_left, limit=state.free_limit)
        ),
    ]
    if state.free_left == 0:
        blocks.append(
            rich.paragraph_html(
                t(
                    "tariff.price_after",
                    price=format_price(state.price_per_invoice_minor),
                    currency=esc(CURRENCY),
                )
            )
        )
    blocks.append(
        rich.paragraph_html(
            t(
                "tariff.balance",
                balance=format_amount(state.balance_minor),
                currency=esc(CURRENCY),
            )
        )
    )

    if state.blocked:
        blocks.append(
            rich.paragraph_html(t("tariff.blocked", reason=esc(state.reason or "")))
        )
        blocks.append(rich.paragraph_html(t("tariff.refill")))
    elif state.in_grace and state.grace_until is not None:
        blocks.append(
            rich.paragraph_html(
                t("tariff.grace", until=state.grace_until.strftime("%d.%m %H:%M UTC"))
            )
        )
    elif state.beyond_free:
        blocks.append(
            rich.paragraph_html(t("tariff.beyond_free", count=state.beyond_free))
        )

    if movements:
        blocks.append(rich.heading_text(t("tariff.movements_title"), size=3))
        for entry in movements:
            sign = "+" if entry.amount_minor >= 0 else "−"
            blocks.append(
                rich.paragraph_html(
                    t(
                        "tariff.movement_line",
                        sign=sign,
                        amount=format_amount(abs(entry.amount_minor)),
                        currency=esc(entry.currency),
                        description=esc((entry.description or "")[:60]),
                    )
                )
            )

    blocks.append(rich.heading_text(t("tariff.packages_title"), size=3))
    blocks.append(
        rich.table(
            [
                (
                    package_title(package.id, package.title),
                    str(package.invoices),
                    format_price(package.price_minor)
                    + f" {CURRENCY}"
                    + (f" · {package.stars} ⭐" if package.stars else ""),
                    format_price(package.per_invoice_minor),
                )
                for package in packages
            ],
            headers=(
                t("tariff.table_package"),
                t("tariff.table_invoices"),
                t("tariff.table_price"),
                t("tariff.table_per_invoice"),
            ),
        )
    )
    blocks.append(rich.paragraph_html(t("tariff.footer")))
    return rich.message(*blocks)


def topup_invoice_text(invoice, package, *, network: str, address: str, links=()) -> str:  # noqa: ANN001
    """Счёт на оплату пакета криптой: адрес и ТОЧНАЯ сумма.

    Сумма показывается та же, что в счёте, вместе с «хвостом»: платёж
    сопоставляется по ней, и округление отправителем оставит деньги
    неопознанными.

    АДРЕС ЗДЕСЬ ОБЯЗАТЕЛЕН, и раньше его тут не было. В подписи к счёту
    стояло «отправьте ровно эту сумму» — без адреса, а сам адрес оставался
    только в записи счёта в базе. Человек, который платит пакет из бота,
    видел сумму, сеть и номер счёта и не видел, куда платить. Дыра нашлась
    вместе с платёжными ссылками: без адреса их тоже не построить.
    """
    return (
        t(
            "topup.invoice",
            title=esc(package_title(package.id, package.title)),
            amount=money(invoice.amount_raw, invoice.decimals),
            asset=esc(invoice.asset),
            network=esc(network),
            invoice=esc(invoice.public_id),
            invoices=package.invoices,
            price=format_price(package.price_minor),
            currency=esc(CURRENCY),
        )
        + "\n"
        + t("topup.address", address=esc(address))
        + wallet_links_text(links)
    )


def wallet_links_text(links) -> str:  # noqa: ANN001 — список PaymentLink
    """Схемы оплаты в виде КОДА для копирования, а не ссылки.

    ЖИВАЯ ПРОВЕРКА 17.10 ОТМЕНИЛА ПРЕЖНЕЕ РЕШЕНИЕ. Я рассчитывал, что схему
    в тексте сообщения Telegram отдаст системе и кошелёк откроется одним
    нажатием. Оказалось иначе: `<a href="solana:…">` Telegram принимает,
    но адрес выбрасывает — покупатель видит подпись без ссылки. На живом
    экране это выглядело так: «Открыть в кошельке • Phantom (Solana Pay)»,
    и ни одного нажатия. Обещание, которое нельзя выполнить, хуже отсутствия
    обещания.

    Поэтому схема печатается КАК ТЕКСТ в теге `code`: её видно целиком,
    её можно выделить и скопировать (долгое нажатие), и она не притворяется
    ссылкой. Кнопками остаются только http(s)-ссылки — они работают.
    """
    from invora.core.payment_links import wallet_title

    links = list(links) if links else []
    if not links:
        return ""
    # СПИСОК СХЕМ УБРАН. Проверено на живом телефоне: Telegram не делает
    # `ethereum:` и `trust://` ссылками — остаётся текст с адресом, который
    # человеку некуда деть. Это не помощь, а шум: он занимает пол-экрана
    # и заставляет думать, что где-то есть нажимаемое. Схемы никуда не делись —
    # они уходят в кнопки через редирект (`core.go_links`) и в ответ API.
    # В сообщении остаётся только предупреждение и то, что действительно
    # работает: адрес и сумма выше, кнопки — ниже.
    return t("link.fallback", wallets=esc(_wallet_titles(links)))


def _wallet_titles(links) -> str:  # noqa: ANN001 — список PaymentLink
    """Перечислить кошельки, для которых есть кнопки, без длинных ссылок."""
    from invora.core.payment_links import wallet_title

    seen: list[str] = []
    for link in links:
        title = wallet_title(link.wallet)
        if title not in seen:
            seen.append(title)
    return ", ".join(seen)


def package_granted_text(package, *, balance_minor: int) -> str:  # noqa: ANN001
    return t(
        "package.granted",
        title=esc(package_title(package.id, package.title)),
        invoices=package.invoices,
        balance=format_amount(balance_minor),
        currency=esc(CURRENCY),
    )


def demo_invoice_text(invoice, *, address: str, network: str = "", links=()) -> str:  # noqa: ANN001
    """Тестовый счёт: адрес и точная сумма, чтобы заплатить самому себе.

    Отдельный текст, а не карточка счёта: здесь цель другая — не разобраться
    в состоянии, а совершить платёж. Поэтому адрес и сумма стоят рядом
    и крупно, без состояния и подтверждений.

    Сеть называется в первой строке, и это не украшение. Тестовый платёж
    берёт первый добавленный кошелёк, поэтому при нескольких кошельках тест
    идёт не через ту сеть, о которой думал мерчант: он ждал проверку TON,
    а получил Tron и не понял, где именно платит. Проверено на живом
    использовании — вопрос «а в какой сети тест?» возник сразу.
    """
    network_line = t("demo.network_line", network=esc(network)) if network else ""
    return (
        t(
            "demo.invoice",
            network_line=network_line,
            amount=money(invoice.amount_raw, invoice.decimals),
            asset=esc(invoice.asset),
            address=esc(address),
            invoice=esc(invoice.public_id),
        )
        + wallet_links_text(links)
    )


def demo_success_text(invoice) -> str:  # noqa: ANN001
    """Поздравление после успешной проверки — и что делать дальше."""
    return t("demo.success", invoice=esc(invoice.public_id))


def code_sample_text(*, base_url: str) -> str:
    """Пример интеграции под копирование.

    Два варианта, потому что аудитория разная: curl — чтобы проверить
    из терминала за минуту, aiogram — потому что целевые мерчанты пишут
    ботов именно на нём.

    Сам код не переводится: в английском каталоге те же команды, а переведены
    только подписи и пояснения к ним. Код читают как код, и перевод сломал бы
    копирование.
    """
    api = (base_url or "https://your-domain").rstrip("/")
    return (
        t("code.title")
        + t("code.curl_title")
        + t("code.curl", api=esc(api))
        + t("code.curl_note")
        + t("code.aiogram_title")
        + t("code.aiogram", api=esc(api))
        + t("code.webhook_title")
        + t("code.webhook_note")
    )


def support_ask_text(merchant: Merchant) -> str:  # noqa: ARG001 — подпись на будущее
    """Приглашение написать в поддержку: что произойдёт с сообщением."""
    return t("support.ask")


def support_owner_text(merchant: Merchant, message_text: str) -> str:
    """Обращение так, как его видит владелец: от кого и что написано.

    Идентификатор обязателен: по нему владелец находит мерчанта в пульте,
    а имя может совпадать у разных людей.
    """
    return t(
        "support.owner",
        title=esc(merchant.title or t("common.merchant")),
        identifier=merchant.telegram_id,
        text=esc(message_text),
    )


def support_sent_text() -> str:
    return t("support.sent")


def support_unavailable_text() -> str:
    return t("support.unavailable")


def access_gate_text() -> str:
    """Экран «доступ приостановлен»: что происходит и как спросить.

    Раньше это была одна строка в ответ на любое сообщение: «доступ
    приостановлен» и тишина. Человек не понимал ни за что, ни к кому
    обратиться, — а пауза «до выяснения» превращалась в молчание с обеих
    сторон. Теперь на экране сказано, что данные целы, где снимается пауза
    и что вопрос дойдёт до человека.
    """
    return t("alert.suspended") + "\n\n" + t("alert.suspended_hint")


def owner_message_text(raw: str, *, can_reply: bool) -> str:
    """Сообщение от владельца сервиса так, как его видит мерчант.

    РАМКА НА ЯЗЫКЕ МЕРЧАНТА, ТЕКСТ — АВТОРСКИЙ И БЕЗ ПЕРЕВОДА. Переводить
    чужие слова нельзя: владелец писал их сам и имел в виду именно их.
    Экранирование обязательно по той же причине, по которой оно нужно
    везде: `<` в тексте сломало бы сообщение целиком.

    `can_reply` — обещание «ответить можно через Поддержку» даётся только
    тому, у кого эта дверь открыта. Обещать её тому, кто ждёт проверки,
    значило бы отправить его в отказ.
    """
    text = t("owner.message", text=esc(raw))
    if can_reply:
        text += t("owner.message_hint")
    return text


def error_text(message: str) -> str:
    return t("error.prefix", message=esc(message))


def invoice_line(invoice: Invoice) -> str:
    return t(
        "payments.invoice_line",
        invoice=esc(invoice.public_id),
        amount=money(invoice.amount_raw, invoice.decimals),
        asset=esc(invoice.asset),
        status=status_label(invoice.status.value),
    )
