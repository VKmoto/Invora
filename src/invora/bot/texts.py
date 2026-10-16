"""Тексты сообщений бота.

Функции чистые: на вход данные, на выход строка. Это позволяет проверять
форматирование тестами, не поднимая Telegram.

Все значения, пришедшие от пользователя (адрес, URL, название), обязательно
экранируются: сообщения отправляются с `parse_mode=HTML`, и неэкранированный
адрес с символами `<` или `&` ломает отправку целиком.
"""

from __future__ import annotations

from datetime import datetime
from html import escape

from invora.chains.base import NATIVE_CONTRACT
from invora.core.assets import NATIVE_DECIMALS, NATIVE_SYMBOLS
from invora.core.money import format_raw
from invora.core.tariffs import CURRENCY, format_amount, format_price
from invora.db.models import ApiKey, Invoice, Merchant, UnmatchedTransfer, Wallet
from invora.db.models import utcnow
from invora.services.merchants import MerchantStats

STATUS_LABELS = {
    "pending": "ожидает оплаты",
    "partial": "оплачен частично",
    "confirming": "ожидает подтверждений",
    "paid": "оплачен",
    "expired": "истёк",
    "cancelled": "отменён",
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


def welcome(merchant: Merchant, *, created: bool) -> str:
    if created:
        return (
            "👋 <b>Invora</b> — приём криптоплатежей в Telegram-боте.\n\n"
            "Мы <b>не храним</b> ваши ключи и <b>не принимаем</b> средства: платежи "
            "идут напрямую в ваш кошелёк.\n\n"
            "С чего начать:\n"
            "1. Добавьте кошелёк — куда принимать оплату\n"
            "2. Выпустите API-ключ — им ваш бот создаёт инвойсы\n"
            "3. Укажите URL вебхука — куда присылать уведомления\n"
            "4. Проверьте платёж в тестовом режиме\n\n"
            "Выберите раздел:"
        )
    return f"С возвращением, {esc(merchant.title or 'мерчант')}!\n\nВыберите раздел:"


def main_menu_summary(stats: MerchantStats) -> str:
    lines = ["<b>Invora</b> — панель управления\n"]
    lines.append(f"Инвойсов всего: <b>{stats.invoices_total}</b>")
    lines.append(f"Оплачено: <b>{stats.by_status.get('paid', 0)}</b>")
    lines.append(f"Ожидают оплаты: <b>{stats.by_status.get('pending', 0)}</b>")
    lines.append(f"Кошельков: <b>{stats.wallets_active}</b>")
    lines.append(f"Активных ключей: <b>{stats.api_keys_active}</b>")
    lines.append(
        "Вебхук: " + ("<b>настроен</b>" if stats.webhook_configured else "<i>не настроен</i>")
    )
    if stats.stars_net:
        lines.append(f"⭐ Звёзд получено: <b>{stats.stars_net}</b>")
    if stats.unmatched_open:
        lines.append(f"\n⚠️ Несопоставленных платежей: <b>{stats.unmatched_open}</b>")
    if not stats.wallets_active:
        lines.append("\nНачните с добавления кошелька.")
    return "\n".join(lines)


def help_text(*, bot_username: str | None = None) -> str:
    lines = [
        "<b>Как это работает</b>\n",
        "Invora — некастодиальный шлюз. Приватные ключи остаются у вас, "
        "средства поступают напрямую на ваш адрес. Мы не можем ни заморозить, "
        "ни вернуть платёж — и не берём процент с оборота.\n",
        "<b>Порядок подключения</b>",
        "1. <b>Кошелёк.</b> Вставьте адрес — для Tron подойдёт и base58 (T…), "
        "и hex (41…).",
        "2. <b>API-ключ.</b> Показывается один раз. Храните как пароль.",
        "3. <b>Вебхук.</b> Укажите HTTPS-адрес. Подпись приходит в заголовке "
        "<code>X-Invora-Signature</code> вида <code>t=…,v1=…</code>: это "
        "HMAC-SHA256 от <code>t + \".\" + тело_запроса</code>.",
        "4. <b>Создание инвойса.</b> <code>POST /v1/invoices</code> с заголовком "
        "<code>Authorization: Bearer &lt;ключ&gt;</code>.",
        "\n<b>Важно про сумму</b>",
        "В ответе приходит сумма с уникальным «хвостом» (например "
        "<code>10.004271</code>). Плательщик должен отправить <b>ровно её</b> — "
        "по хвосту платёж сопоставляется с инвойсом. Если сумму округлят, "
        "платёж попадёт в раздел «Несопоставленные», и его можно привязать "
        "вручную.",
        "\n<b>События вебхука</b>",
        "<code>payment.confirmed</code> — можно выдавать товар",
        "<code>payment.reverted</code> — платёж исчез из цепи (реорг), товар надо отозвать",
        "<code>invoice.expired</code> — срок вышел",
        "\n<i>Адрес может быть записан в разных форматах — это главная причина "
        "«потерянных» платежей. Поэтому адрес проверяется при добавлении.</i>",
    ]
    if bot_username:
        lines.append(f"\nДокументация API: <code>GET /docs</code> на вашем домене.")
    return "\n".join(lines)


def wallets_text(wallets: list[Wallet]) -> str:
    if not wallets:
        return (
            "👛 <b>Кошельки</b>\n\nПока ни одного. Добавьте адрес, на который "
            "хотите принимать оплату."
        )
    lines = ["👛 <b>Кошельки</b>\n"]
    for index, wallet in enumerate(wallets, start=1):
        lines.append(
            f"{index}. <b>{esc(wallet.network.upper())} · {esc(wallet.asset)}</b>\n"
            f"   <code>{esc(wallet.address_norm)}</code>"
        )
        if wallet.address != wallet.address_norm:
            lines.append(f"   <i>исходная форма: {esc(wallet.address)}</i>")
        lines.append(f"   атрибуция: {'уникальная сумма' if wallet.mode.value == 'amount' else 'HD-адреса'}")
    lines.append(
        "\n<i>Отключить кошелёк с активными инвойсами нельзя — дождитесь их закрытия.</i>"
    )
    return "\n".join(lines)


def wallet_added_text(wallet: Wallet) -> str:
    lines = [
        "✅ Кошелёк добавлен\n",
        f"Сеть: <b>{esc(wallet.network.upper())}</b>",
        f"Актив: <b>{esc(wallet.asset)}</b>",
        f"Адрес: <code>{esc(wallet.address_norm)}</code>",
    ]
    if wallet.address != wallet.address_norm:
        lines.append(
            f"\n<i>Адрес сохранён в канонической форме. Исходная запись: "
            f"<code>{esc(wallet.address)}</code></i>"
        )
    lines.append("\nТеперь выпустите API-ключ, чтобы бот мог создавать инвойсы.")
    return "\n".join(lines)


def keys_text(keys: list[ApiKey]) -> str:
    if not keys:
        return (
            "🔑 <b>API-ключи</b>\n\nПока ни одного. Ключ нужен, чтобы ваш бот "
            "создавал инвойсы через API."
        )
    lines = ["🔑 <b>API-ключи</b>\n"]
    for index, key in enumerate(keys, start=1):
        state = "отозван" if key.revoked_at else "активен"
        used = (
            key.last_used_at.strftime("%d.%m.%Y %H:%M") if key.last_used_at else "не использовался"
        )
        lines.append(
            f"{index}. <code>{esc(key.prefix)}…</code> — <b>{state}</b>\n"
            f"   создан: {key.created_at.strftime('%d.%m.%Y')}, использован: {used}"
        )
        if key.label:
            lines.append(f"   метка: {esc(key.label)}")
    lines.append(
        "\n<i>Полное значение ключа показывается только один раз — при выпуске. "
        "В базе лежит только его хеш.</i>"
    )
    return "\n".join(lines)


def key_issued_text(full_key: str) -> str:
    return (
        "🔑 <b>API-ключ выпущен</b>\n\n"
        f"<code>{esc(full_key)}</code>\n\n"
        "⚠️ <b>Скопируйте сейчас.</b> Это единственный раз, когда ключ виден: "
        "в базе хранится только его хеш, восстановить невозможно.\n\n"
        "Запрос к API:\n"
        "<code>curl -X POST https://&lt;ваш-домен&gt;/v1/invoices \\\n"
        "  -H \"Authorization: Bearer " + esc(full_key) + "\" \\\n"
        "  -H \"Content-Type: application/json\" \\\n"
        "  -d '{\"amount\":\"10.50\"}'</code>"
    )


def webhook_text(merchant: Merchant, *, secret: str | None, delivered: int = 0, failed: int = 0) -> str:
    lines = ["🔔 <b>Вебхук</b>\n"]
    if merchant.webhook_url:
        lines.append(f"URL: <code>{esc(merchant.webhook_url)}</code>")
    else:
        lines.append("URL: <i>не задан — уведомления о платежах не доставляются</i>")

    if secret:
        lines.append(f"\nСекрет для проверки подписи:\n<code>{esc(secret)}</code>")
    elif merchant.webhook_secret_enc:
        lines.append("\nСекрет: <b>задан</b> (нажмите «Показать секрет», чтобы увидеть)")
    else:
        lines.append("\nСекрет: <i>не создан</i>")

    if merchant.webhook_url:
        lines.append(
            "\nПроверка подписи:\n"
            "<code>HMAC-SHA256(secret, f\"{t}.{body}\")</code>,\n"
            "заголовок <code>X-Invora-Signature: t=…,v1=…</code>"
        )
    if failed:
        lines.append(
            f"\n⚠️ Не доставлено после всех попыток: <b>{failed}</b>\n"
            "<i>Нажмите «Повторить», чтобы отправить событие заново.</i>"
        )
    if delivered:
        # Показывается ВМЕСТЕ с провалами, а не вместо них: «доставлено 120»
        # без числа провалов читается как «всё в порядке», даже когда это
        # не так. По той же причине число не прячется, когда провалов нет:
        # пустой экран не отличить от «вебхук выключен».
        lines.append(f"\n✅ Доставлено событий: <b>{delivered}</b>")
    return "\n".join(lines)


def stats_text(stats: MerchantStats) -> str:
    lines = ["📊 <b>Статистика</b>\n"]
    lines.append(f"Всего инвойсов: <b>{stats.invoices_total}</b>")
    for status, label in STATUS_LABELS.items():
        lines.append(f"  · {label}: {stats.by_status.get(status, 0)}")
    lines.append(f"\nОплачено за 7 дней: <b>{stats.paid_last_7_days}</b>")

    if stats.volumes:
        lines.append("\n<b>Получено по активам</b>")
        for line in stats.volumes:
            lines.append(
                f"  · {esc(line.network.upper())} {esc(line.asset)}: "
                f"<b>{money(line.received_raw, line.decimals)}</b> "
                f"({line.invoices} инв.)"
            )
    else:
        lines.append("\n<i>Подтверждённых платежей пока нет.</i>")

    if stats.stars_payments or stats.stars_refunded:
        lines.append("\n<b>Telegram Stars</b>")
        lines.append(f"  · получено: <b>{stats.stars_net}</b> ⭐ ({stats.stars_payments} платежей)")
        if stats.stars_refunded:
            lines.append(f"  · возвращено: {stats.stars_refunded} ⭐")

    lines.append(f"\nКошельков активно: {stats.wallets_active}")
    lines.append(f"Ключей активно: {stats.api_keys_active}")
    lines.append(f"Несопоставленных: {stats.unmatched_open}")
    return "\n".join(lines)


def unmatched_text(
    transfers: list[UnmatchedTransfer], wallets_by_id: dict[int, Wallet]
) -> str:
    if not transfers:
        return (
            "✅ <b>Несопоставленные платежи</b>\n\nПусто. Все входящие переводы "
            "сопоставлены с инвойсами."
        )
    lines = [
        "⚠️ <b>Несопоставленные платежи</b>\n",
        "Эти переводы пришли на ваши адреса, но их сумма не совпала ни с одним "
        "активным инвойсом — обычно потому, что плательщик округлил сумму. "
        "Деньги уже у вас: привяжите платёж к инвойсу вручную или оставьте как есть.\n",
    ]
    for transfer in transfers:
        wallet = wallets_by_id.get(transfer.wallet_id)
        asset = wallet.asset if wallet else "?"
        decimals = 6
        header = f"<b>#{transfer.id}</b>"
        if transfer.contract == NATIVE_CONTRACT:
            # Монета сети, а не токен. Показать её как актив кошелька значило бы
            # соврать: мерчант прочитал бы «1.006897 USDT» там, где пришло
            # 1.006897 TRX, и решил бы, что платёж дошёл.
            symbol = NATIVE_SYMBOLS.get(transfer.network, "монета сети")
            native_decimals = NATIVE_DECIMALS.get(transfer.network, 6)
            lines.append(
                f"{header} — {money(transfer.amount_raw, native_decimals)} {esc(symbol)} ⚠️\n"
                "   <b>Это монета сети, а не токен.</b> Оплатой не считается, "
                "инвойс не закрыт. Вернуть перевод нельзя: ключей от адреса "
                "у сервиса нет.\n"
                f"   от <code>{esc(short_hash(transfer.from_address, 12))}</code>\n"
                f"   tx <code>{esc(short_hash(transfer.tx_hash, 16))}</code>, "
                f"блок {transfer.block_number}"
            )
            continue
        lines.append(
            f"{header} — {money(transfer.amount_raw, decimals)} {esc(asset)}\n"
            f"   от <code>{esc(short_hash(transfer.from_address, 12))}</code>\n"
            f"   tx <code>{esc(short_hash(transfer.tx_hash, 16))}</code>, блок {transfer.block_number}"
        )
        # Комментарий плательщика — лучшая подсказка при ручной привязке:
        # номер заказа, написанный им самим, надёжнее любых догадок по сумме.
        if getattr(transfer, "comment", None):
            lines.append(f"   💬 <i>{esc(transfer.comment)}</i>")
    return "\n".join(lines)


def unmatched_bound_text(transfer: UnmatchedTransfer, invoice: Invoice, kind: str) -> str:
    labels = {
        "paid": "инвойс закрыт",
        "overpaid": "инвойс закрыт с переплатой",
        "partial": "зачислена частичная оплата",
        "none": "сумма не зачтена",
    }
    return (
        "✅ Перевод привязан\n\n"
        f"Перевод <b>#{transfer.id}</b> → инвойс <code>{esc(invoice.public_id)}</code>\n"
        f"Получено: <b>{money(invoice.received_raw, invoice.decimals)}</b> "
        f"из {money(invoice.amount_raw, invoice.decimals)} {esc(invoice.asset)}\n"
        f"Результат: {labels.get(kind, kind)}"
    )


def recent_payments_text(rows: list[tuple]) -> str:
    if not rows:
        return "💸 <b>Платежи</b>\n\nПодтверждённых платежей пока нет."
    lines = ["💸 <b>Последние платежи</b>\n"]
    for invoice, amount_raw, tx_hash in rows:
        lines.append(
            f"· {money(amount_raw, invoice.decimals)} {esc(invoice.asset)} — "
            f"<code>{esc(short_hash(invoice.public_id, 12))}</code>\n"
            f"  tx <code>{esc(short_hash(tx_hash, 16))}</code>"
        )
    return "\n".join(lines)


#: Что делать по каждому состоянию счёта. Подсказка адресована мерчанту,
#: а не покупателю: он перескажет её клиенту своими словами.
STATUS_HINTS = {
    "pending": "ждём оплату — отправьте клиенту точную сумму с «хвостом»",
    "partial": "пришла часть суммы: доплата зачтётся, если клиент дошлёт остаток",
    "confirming": "платёж найден в цепи, ждём подтверждений — товар пока не выдавайте",
    "paid": "оплачен — можно выдавать товар",
    "expired": "срок вышел: создайте новый счёт, этот уже не оплатится по хвосту",
    "cancelled": "счёт отменён мерчантом: платить по нему больше не нужно",
}


#: Значок состояния перевода. Откат помечен отдельно и заметно: платёж,
#: исчезнувший из цепи, — это отозванный товар, и узнать о нём надо сразу.
TRANSFER_MARKS = {
    "detected": "⏳",
    "confirming": "🔄",
    "confirmed": "✅",
    "reorged": "⚠️",
}


def payments_text(
    rows: list[tuple], *, page: int, pages: int, total: int
) -> str:
    """Список зачислений с листанием.

    Пустой список и отсутствие страниц — разные вещи, поэтому общее число
    показывается всегда: иначе непонятно, платежей правда нет или их
    не видно из-за листания.
    """
    if not total:
        return (
            "💸 <b>Платежи</b>\n\nПлатежей пока нет.\n\n"
            "<i>Как только клиент оплатит счёт, платёж появится здесь, "
            "а ваш бот получит событие вебхука.</i>"
        )
    lines = [
        f"💸 <b>Платежи</b> — всего {total}, страница {page + 1} из {max(1, pages)}",
        "",
    ]
    for invoice, transfer in rows:
        status = getattr(transfer.status, "value", str(transfer.status))
        mark = TRANSFER_MARKS.get(status, "•")
        stamp = ""
        if invoice.paid_at:
            stamp = " · " + invoice.paid_at.strftime("%d.%m %H:%M")
        lines.append(
            f"{mark} <b>{money(transfer.amount_raw, invoice.decimals)} "
            f"{esc(invoice.asset)}</b>{stamp}\n"
            f"  счёт <code>{esc(invoice.public_id)}</code>, "
            f"tx <code>{esc(short_hash(transfer.tx_hash, 12))}</code>"
        )
    if any(
        getattr(transfer.status, "value", "") == "reorged" for _inv, transfer in rows
    ):
        lines += [
            "",
            "⚠️ <i>Перевод исчез из цепи (реорг). Товар по такому платежу "
            "надо отозвать.</i>",
        ]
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
        f"🧾 <b>Счёт {esc(invoice.public_id)}</b>",
        "",
        f"Состояние: <b>{esc(STATUS_LABELS.get(status, status))}</b> "
        f"— {esc(STATUS_HINTS.get(status, ''))}",
        f"К оплате: <b>{money(invoice.amount_raw, invoice.decimals)} "
        f"{esc(invoice.asset)}</b> ({esc(invoice.network)})",
    ]
    if invoice.received_raw:
        lines.append(
            f"Получено: <b>{money(invoice.received_raw, invoice.decimals)}</b>"
            + (
                f", переплата {money(invoice.overpaid_raw, invoice.decimals)}"
                if invoice.overpaid_raw
                else ""
            )
        )
    if card.wallet is not None:
        lines.append(f"Адрес: <code>{esc(card.wallet.address_norm)}</code>")

    if status in ("pending", "partial"):
        left = invoice.expires_at - current
        minutes = int(left.total_seconds() // 60)
        if minutes > 0:
            lines.append(f"Осталось: <b>{minutes} мин</b>")
        else:
            lines.append("Срок истёк — обновите состояние.")
        if card.transactions:
            # Перевод уже виден, а состояние ещё не сменилось: показываем это
            # прямо, чтобы карточка не противоречила сама себе. Мерчант должен
            # понимать, что деньги на подходе, даже если статус отстал.
            lines.append(
                f"Найден перевод: подтверждений <b>{card.confirmations}</b> "
                f"из {invoice.confirmations_required}"
            )
    if status == "confirming":
        lines.append(
            f"Подтверждений: <b>{card.confirmations}</b> "
            f"из {invoice.confirmations_required}"
        )
    if invoice.paid_at:
        lines.append(f"Оплачен: {invoice.paid_at.strftime('%d.%m %H:%M UTC')}")

    if card.transactions:
        lines += ["", "<b>Переводы</b>"]
        for item in card.transactions:
            lines.append(
                f"· {money(item.amount_raw, invoice.decimals)} {esc(invoice.asset)} "
                f"— <code>{esc(short_hash(item.tx_hash, 16))}</code>, "
                f"подтверждений {item.confirmations}"
            )
    else:
        lines += ["", "<i>Переводов по этому счёту ещё не было.</i>"]
    return "\n".join(lines)


def invoice_cancel_ask_text(card) -> str:  # noqa: ANN001
    """Подтверждение отмены: что именно произойдёт.

    В подтверждении написано не «вы уверены?», а последствия — так же, как
    в опасных действиях админ-пульта. И отдельно сказано, чего отмена
    НЕ делает: деньги, если они уже в пути, она не вернёт.
    """
    invoice = card.invoice
    return (
        f"🚫 <b>Отменить счёт {esc(invoice.public_id)}?</b>\n\n"
        f"К оплате: <b>{money(invoice.amount_raw, invoice.decimals)} "
        f"{esc(invoice.asset)}</b> ({esc(invoice.network)})\n\n"
        "Что произойдёт: счёт перестанет ждать оплату, а занятая сумма "
        "вернётся в оборот — новый счёт сможет получить такой же хвост.\n"
        "Если клиент уже отправил перевод, отменять не нужно: платёж по "
        "отменённому счёту не зачтётся и попадёт в «Несопоставленные»."
    )


def new_invoice_amount_text(wallet, *, left: int) -> str:  # noqa: ANN001 — кошелёк мерчанта
    """Попросить сумму для счёта, выставленного вручную.

    Сказано три вещи, которых иначе не узнать: сколько ручных счетов осталось,
    что счёт НАСТОЯЩИЙ (попадёт в статистику и в бесплатный лимит) и что
    запятая в сумме допустима — её пишут по-русски, и отказ из-за неё выглядел
    бы поломкой.
    """
    return (
        "➕ <b>Новый счёт</b>\n\n"
        f"Сеть: <b>{esc(wallet.network.upper())}</b>, "
        f"актив: <b>{esc(wallet.asset)}</b>\n"
        f"Осталось ручных счетов: <b>{left}</b>\n\n"
        "Пришлите сумму — например <code>1.5</code> или <code>0,5</code>.\n\n"
        "<i>Счёт настоящий: он попадёт в статистику и учтётся в бесплатном "
        "лимите. Дальше откроется обычная карточка счёта — та же, что "
        "у платежей ваших клиентов, с обновлением и отменой.</i>"
    )


def manual_invoices_exhausted_text(*, limit: int) -> str:
    """Ручные счета кончились: объяснить, что делать дальше.

    Отказ без выхода читается как поломка, поэтому названы оба пути: API
    (он не ограничен) и просьба к владельцу сервиса поднять предел.
    """
    return (
        "➕ <b>Новый счёт</b>\n\n"
        f"Ручных счетов из меню больше нет: израсходованы все <b>{limit}</b>.\n\n"
        "Это ограничение инструмента, а не тарифа: счета из API не ограничены "
        "и работают как обычно. Если ручные счёты нужны ещё — напишите "
        "владельцу сервиса, предел поднимается настройкой."
    )


def stars_rejected_text(reason: str) -> str:
    """Telegram отклонил счёт на звёзды: назвать причину и что проверить.

    ЗАЧЕМ ОТДЕЛЬНЫЙ ТЕКСТ. Счёт выставляет сам Telegram, и отказ означает
    настройку бота, а не сбой сервиса. Владелец читает чат, а не журнал
    хостинга: «внутренняя ошибка» не подсказывает, что чинить, и разбор
    превращается в переписку — так и было при первой живой оплате звёздами.
    """
    return (
        "⚠️ <b>Telegram отклонил счёт на звёзды</b>\n\n"
        f"Причина от Telegram: <code>{esc(reason)}</code>\n\n"
        "Звёздный счёт выставляет сам Telegram, поэтому отказ — это про\n"
        "настройку бота, а не про наш сервис. Что проверить: в @BotFather\n"
        "у бота должны быть включены платежи (<b>Bot Settings → Payments</b>).\n\n"
        "<i>Оплата криптой от этого не зависит — она работает всегда.</i>"
    )


def topup_network_ask_text(package) -> str:  # noqa: ANN001 — Package из core.tariffs
    """Спросить сеть для оплаты пакета.

    Спрашиваем, когда наши адреса приёма есть в нескольких сетях: счёт
    выставляется в ОДНОЙ, и выбрать её за покупателя значит однажды выставить
    счёт в сети, которой у него нет. Отдельно сказано, что сеть важна:
    перевод из другой сети по этому счёту не зачтётся.
    """
    return (
        f"💳 <b>Оплата пакета «{esc(package.title)}»</b>\n\n"
        f"{format_price(package.price_minor)} {esc(CURRENCY)} · "
        f"{package.invoices} инвойсов\n\n"
        "В какой сети выставить счёт? Платить нужно в той же сети: "
        "перевод из другой по этому счёту не зачтётся."
    )


def tariff_text(state, movements: list, *, packages) -> str:  # noqa: ANN001
    """Экран «Тариф и баланс».

    Показывает РОВНО то, что нужно, чтобы решить «платить или нет»: сколько
    осталось бесплатных, сколько на балансе, сколько стоит счёт дальше и что
    даёт каждый пакет. Никаких «свяжитесь с нами» вместо цены.
    """
    lines = [
        "💎 <b>Тариф и баланс</b>",
        "",
        f"Тариф: <b>{esc(state.plan)}</b>",
        f"Бесплатных инвойсов в этом месяце: <b>{state.free_left}</b> "
        f"из {state.free_limit}",
    ]
    if state.free_left == 0:
        lines.append(
            f"Дальше каждый счёт стоит "
            f"<b>{format_price(state.price_per_invoice_minor)} "
            f"{esc(CURRENCY)}</b>"
        )
    lines += [
        "",
        f"Баланс: <b>{format_amount(state.balance_minor)} {esc(CURRENCY)}</b>",
    ]

    if state.blocked:
        lines += [
            "",
            f"⛔️ <b>Выставлять счета нельзя: {esc(state.reason or '')}</b>",
            "Пополните баланс, чтобы продолжить.",
        ]
    elif state.in_grace and state.grace_until is not None:
        lines += [
            "",
            "⚠️ Бесплатные кончились, баланс исчерпан. Сервис продолжает "
            f"работать до <b>{state.grace_until.strftime('%d.%m %H:%M UTC')}</b>, "
            "потом счета перестанут создаваться.",
        ]
    elif state.beyond_free:
        lines += [
            "",
            f"Сверх бесплатных выставлено счетов: <b>{state.beyond_free}</b>",
        ]

    if movements:
        lines += ["", "<b>Движения баланса</b>"]
        for entry in movements:
            sign = "+" if entry.amount_minor >= 0 else "−"
            lines.append(
                f"· {sign}{format_amount(abs(entry.amount_minor))} "
                f"{esc(entry.currency)} — {esc((entry.description or '')[:60])}"
            )

    lines += ["", "<b>Пакеты инвойсов</b>"]
    for package in packages:
        per = format_price(package.per_invoice_minor)
        stars = f", {package.stars} ⭐" if package.stars else ""
        lines.append(
            f"· <b>{esc(package.title)}</b> — {package.invoices} инвойсов за "
            f"<b>{format_price(package.price_minor)} {esc(CURRENCY)}</b>{stars}\n"
            f"   это {per} {esc(CURRENCY)} за инвойс"
        )
    lines += ["", "<i>Купленный пакет начисляется на баланс сразу после оплаты.</i>"]
    return "\n".join(lines)


def topup_invoice_text(invoice, package, *, network: str) -> str:  # noqa: ANN001
    """Счёт на оплату пакета криптой: адрес и ТОЧНАЯ сумма.

    Сумма показывается та же, что в счёте, вместе с «хвостом»: платёж
    сопоставляется по ней, и округление отправителем оставит деньги
    неопознанными.
    """
    return (
        f"🧾 <b>Оплата пакета «{esc(package.title)}»</b>\n\n"
        f"Сумма: <b>{money(invoice.amount_raw, invoice.decimals)} "
        f"{esc(invoice.asset)}</b>\n"
        f"Сеть: <b>{esc(network)}</b>\n"
        f"Счёт: <code>{esc(invoice.public_id)}</code>\n\n"
        "Отправьте <b>ровно эту сумму</b> — по «хвосту» платёж находит ваш счёт. "
        "Если округлить, деньги придут, но зачислятся вручную.\n\n"
        f"<i>Пакет: {package.invoices} инвойсов за "
        f"{format_price(package.price_minor)} {esc(CURRENCY)}.</i>"
    )


def package_granted_text(package, *, balance_minor: int) -> str:  # noqa: ANN001
    return (
        f"✅ <b>Пакет «{esc(package.title)}» начислен</b>\n\n"
        f"Инвойсов в пакете: <b>{package.invoices}</b>\n"
        f"Баланс: <b>{format_amount(balance_minor)} {esc(CURRENCY)}</b>\n\n"
        "Списание идёт автоматически после исчерпания бесплатных."
    )


def demo_invoice_text(invoice, *, address: str, network: str = "") -> str:  # noqa: ANN001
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
    network_line = f"Сеть: <b>{esc(network)}</b>\n\n" if network else ""
    return (
        "🧪 <b>Тестовый платёж</b>\n\n"
        f"{network_line}"
        "Проверим весь путь целиком: вы отправите минимальную сумму себе же, "
        "а сервис её найдёт, подтвердит и покажет.\n\n"
        f"Отправьте ровно <b>{money(invoice.amount_raw, invoice.decimals)} "
        f"{esc(invoice.asset)}</b>\n"
        f"на адрес\n<code>{esc(address)}</code>\n\n"
        f"Счёт: <code>{esc(invoice.public_id)}</code>, "
        "действует 30 минут.\n\n"
        "<i>«Хвост» суммы обязателен: именно по нему платёж связывается "
        "с этим счётом. Округлите — и он попадёт в несопоставленные.</i>\n\n"
        "После отправки нажмите «Проверить»."
    )


def demo_success_text(invoice) -> str:  # noqa: ANN001
    """Поздравление после успешной проверки — и что делать дальше."""
    return (
        "✅ <b>Платёж прошёл весь путь</b>\n\n"
        f"Счёт <code>{esc(invoice.public_id)}</code> оплачен, "
        "подтверждения собраны, событие вебхука поставлено в очередь.\n\n"
        "Значит, работает: кошелёк принимает, индексер видит, сопоставление "
        "находит, подтверждения считаются.\n\n"
        "Дальше — встроить вызов в своего бота. Готовый пример: раздел "
        "«Помощь» → «Пример кода»."
    )


def code_sample_text(*, base_url: str) -> str:
    """Пример интеграции под копирование.

    Два варианта, потому что аудитория разная: curl — чтобы проверить
    из терминала за минуту, aiogram — потому что целевые мерчанты пишут
    ботов именно на нём.
    """
    api = (base_url or "https://ваш-домен").rstrip("/")
    return (
        "📋 <b>Пример кода</b>\n\n"
        "<b>1. Из терминала (проверить за минуту)</b>\n"
        "<pre>curl -X POST "
        f"{esc(api)}/v1/invoices \\\n"
        "  -H \"Authorization: Bearer ВАШ_КЛЮЧ\" \\\n"
        "  -H \"Content-Type: application/json\" \\\n"
        "  -d '{\"amount\": \"10.00\", \"asset\": \"USDT\",\n"
        "       \"network\": \"tron\", \"ttl_seconds\": 1800}'</pre>\n"
        "В ответе придёт <code>amount</code> с «хвостом» и адрес. Покажите "
        "эту сумму покупателю — он должен отправить ровно её.\n\n"
        "<b>2. В боте на aiogram</b>\n"
        "<pre>import httpx\n\n"
        "async def create_payment(amount: str) -> dict:\n"
        "    async with httpx.AsyncClient() as client:\n"
        "        response = await client.post(\n"
        f"            \"{esc(api)}/v1/invoices\",\n"
        "            headers={\"Authorization\": f\"Bearer {API_KEY}\"},\n"
        "            json={\"amount\": amount, \"asset\": \"USDT\",\n"
        "                  \"network\": \"tron\"},\n"
        "            timeout=15,\n"
        "        )\n"
        "        response.raise_for_status()\n"
        "        return response.json()</pre>\n"
        "<b>3. Событие вебхука</b>\n"
        "Когда платёж подтверждён, придёт <code>payment.confirmed</code> "
        "с заголовком <code>X-Invora-Signature</code>. Проверяйте подпись "
        "и выдавайте товар только по этому событию."
    )


def error_text(message: str) -> str:
    return f"⚠️ {esc(message)}"


def invoice_line(invoice: Invoice) -> str:
    return (
        f"<code>{esc(invoice.public_id)}</code> — "
        f"{money(invoice.amount_raw, invoice.decimals)} {esc(invoice.asset)} "
        f"({STATUS_LABELS.get(invoice.status.value, invoice.status.value)})"
    )
