"""Русский каталог: все тексты и подписи кнопок бота.

ЗДЕСЬ ТОЛЬКО ТЕКСТ, НИКАКОЙ ЛОГИКИ. Порядок, склонения и числа считает код
(`texts.py`), а сюда приходят готовые значения. Так один и тот же текст легко
проверить на обоих языках и невозможно «потерять» при правке логики.

ЧТО В ШАБЛОНАХ. `{имя}` — подстановка, `{{` и `}}` — литеральные фигурные
скобки (нужны в примерах кода: там JSON и f-строки). Ключи без подстановок
возвращаются как есть, поэтому скобки в них можно писать свободно — но
единообразие важнее: помечаем всегда.
"""

from __future__ import annotations

MESSAGES: dict[str, str] = {
    # --- Общее ---------------------------------------------------------
    "common.merchant": "мерчант",
    "common.invoice_short": "инв.",
    "common.native_coin": "монета сети",
    # --- Подписи кнопок ------------------------------------------------
    "btn.stats": "📊 Статистика",
    "btn.payments": "🧾 Платежи",
    "btn.new_invoice": "➕ Создать счёт",
    "btn.wallets": "👛 Кошельки",
    "btn.keys": "🔑 API-ключи",
    "btn.webhook": "🔔 Вебхук",
    "btn.unmatched": "⚠️ Несопоставленные",
    "btn.tariff": "💎 Тариф и баланс",
    "btn.demo": "🧪 Тестовый платёж",
    "btn.help": "❓ Помощь",
    "btn.admin": "🛠 Пульт",
    "btn.menu": "🏠 В меню",
    "btn.back_to_menu": "◀️ В меню",
    "btn.cancel": "Отмена",
    "btn.code_sample": "📋 Пример кода",
    "btn.check": "✅ Проверить",
    "btn.i_paid": "✅ Я оплатил — проверить",
    "btn.find_invoice": "🔍 Найти счёт",
    "btn.refresh": "🔄 Обновить",
    "btn.cancel_invoice": "🚫 Отменить счёт",
    "btn.to_payments": "◀️ К платежам",
    "btn.confirm_cancel": "🚫 Да, отменить",
    "btn.keep": "Оставить",
    "btn.add_wallet": "➕ Добавить кошелёк",
    "btn.disable_wallet": "🗑 Отключить {network} · {asset}",
    "btn.wallet_choice": "{network} · {asset}",
    "btn.demo_network": "🧪 {network} · {asset}",
    "btn.asset_choice": "{symbol} ({decimals} знаков)",
    "btn.issue_key": "➕ Выпустить ключ",
    "btn.revoke_key": "🗑 Отозвать {prefix}…",
    "btn.hook_change_url": "✏️ Изменить URL",
    "btn.hook_set_url": "✏️ Указать URL",
    "btn.hook_rotate": "🔑 Сменить секрет",
    "btn.hook_show": "👁 Показать секрет",
    "btn.hook_clear": "🚫 Отключить",
    "btn.hook_resend": "🔁 Повторить #{number}",
    "btn.bind_transfer": "🔗 Привязать #{number}",
    "btn.crypto": "💳 {title} · {invoices} — криптой",
    "btn.stars": "⭐ {title} · {invoices} — {stars} звёзд",
    # --- Названия пакетов ----------------------------------------------
    "package.start.title": "Старт",
    "package.growth.title": "Рост",
    "package.scale.title": "Масштаб",
    # --- Состояния счёта -----------------------------------------------
    "status.pending": "ожидает оплаты",
    "status.partial": "оплачен частично",
    "status.confirming": "ожидает подтверждений",
    "status.paid": "оплачен",
    "status.expired": "истёк",
    "status.cancelled": "отменён",
    "hint.pending": "ждём оплату — отправьте клиенту точную сумму с «хвостом»",
    "hint.partial": "пришла часть суммы: доплата зачтётся, если клиент дошлёт остаток",
    "hint.confirming": "платёж найден в цепи, ждём подтверждений — товар пока не выдавайте",
    "hint.paid": "оплачен — можно выдавать товар",
    "hint.expired": "срок вышел: создайте новый счёт, этот уже не оплатится по хвосту",
    "hint.cancelled": "счёт отменён мерчантом: платить по нему больше не нужно",
    # --- Приветствие и главное меню ------------------------------------
    "welcome.new": (
        "👋 <b>Invora</b> — приём криптоплатежей в Telegram-боте.\n\n"
        "Мы <b>не храним</b> ваши ключи и <b>не принимаем</b> средства: платежи "
        "идут напрямую в ваш кошелёк.\n\n"
        "С чего начать:\n"
        "1. Добавьте кошелёк — куда принимать оплату\n"
        "2. Выпустите API-ключ — им ваш бот создаёт инвойсы\n"
        "3. Укажите URL вебхука — куда присылать уведомления\n"
        "4. Проверьте платёж в тестовом режиме\n\n"
        "Выберите раздел:"
    ),
    "welcome.back": "С возвращением, {title}!\n\nВыберите раздел:",
    "main.title": "<b>Invora</b> — панель управления\n",
    "main.invoices_total": "Инвойсов всего: <b>{count}</b>",
    "main.paid": "Оплачено: <b>{count}</b>",
    "main.pending": "Ожидают оплаты: <b>{count}</b>",
    "main.wallets": "Кошельков: <b>{count}</b>",
    "main.keys": "Активных ключей: <b>{count}</b>",
    "main.webhook_on": "Вебхук: <b>настроен</b>",
    "main.webhook_off": "Вебхук: <i>не настроен</i>",
    "main.stars": "⭐ Звёзд получено: <b>{count}</b>",
    "main.unmatched": "\n⚠️ Несопоставленных платежей: <b>{count}</b>",
    "main.start_hint": "\nНачните с добавления кошелька.",
    # --- Помощь --------------------------------------------------------
    "help.title": "<b>Как это работает</b>\n",
    "help.intro": (
        "Invora — некастодиальный шлюз. Приватные ключи остаются у вас, "
        "средства поступают напрямую на ваш адрес. Мы не можем ни заморозить, "
        "ни вернуть платёж — и не берём процент с оборота.\n"
    ),
    "help.order_title": "<b>Порядок подключения</b>",
    "help.step1": (
        "1. <b>Кошелёк.</b> Вставьте адрес — для Tron подойдёт и base58 (T…), "
        "и hex (41…)."
    ),
    "help.step2": "2. <b>API-ключ.</b> Показывается один раз. Храните как пароль.",
    "help.step3": (
        "3. <b>Вебхук.</b> Укажите HTTPS-адрес. Подпись приходит в заголовке "
        "<code>X-Invora-Signature</code> вида <code>t=…,v1=…</code>: это "
        "HMAC-SHA256 от <code>t + \".\" + тело_запроса</code>."
    ),
    "help.step4": (
        "4. <b>Создание инвойса.</b> <code>POST /v1/invoices</code> с заголовком "
        "<code>Authorization: Bearer &lt;ключ&gt;</code>."
    ),
    "help.amount_title": "\n<b>Важно про сумму</b>",
    "help.amount_body": (
        "В ответе приходит сумма с уникальным «хвостом» (например "
        "<code>10.004271</code>). Плательщик должен отправить <b>ровно её</b> — "
        "по хвосту платёж сопоставляется с инвойсом. Если сумму округлят, "
        "платёж попадёт в раздел «Несопоставленные», и его можно привязать "
        "вручную."
    ),
    "help.events_title": "\n<b>События вебхука</b>",
    "help.event_confirmed": "<code>payment.confirmed</code> — можно выдавать товар",
    "help.event_reverted": (
        "<code>payment.reverted</code> — платёж исчез из цепи (реорг), товар надо отозвать"
    ),
    "help.event_expired": "<code>invoice.expired</code> — срок вышел",
    "help.note": (
        "\n<i>Адрес может быть записан в разных форматах — это главная причина "
        "«потерянных» платежей. Поэтому адрес проверяется при добавлении.</i>"
    ),
    "help.docs": "\nДокументация API: <code>GET /docs</code> на вашем домене.",
    # --- Кошельки ------------------------------------------------------
    "wallets.empty": (
        "👛 <b>Кошельки</b>\n\nПока ни одного. Добавьте адрес, на который "
        "хотите принимать оплату."
    ),
    "wallets.title": "👛 <b>Кошельки</b>\n",
    "wallets.item": "{index}. <b>{network} · {asset}</b>\n   <code>{address}</code>",
    "wallets.original_form": "   <i>исходная форма: {address}</i>",
    "wallets.attribution": "   атрибуция: {mode}",
    "wallets.mode_amount": "уникальная сумма",
    "wallets.mode_hd": "HD-адреса",
    "wallets.footer": (
        "\n<i>Отключить кошелёк с активными инвойсами нельзя — дождитесь их закрытия.</i>"
    ),
    "wallet.added_title": "✅ Кошелёк добавлен\n",
    "wallet.field_network": "Сеть: <b>{network}</b>",
    "wallet.field_asset": "Актив: <b>{asset}</b>",
    "wallet.field_address": "Адрес: <code>{address}</code>",
    "wallet.canonical_note": (
        "\n<i>Адрес сохранён в канонической форме. Исходная запись: "
        "<code>{address}</code></i>"
    ),
    "wallet.next_step": "\nТеперь выпустите API-ключ, чтобы бот мог создавать инвойсы.",
    "wallet.ask_address": "Пришлите адрес кошелька, на который принимать оплату.",
    "wallet.hint_tron": (
        "Для Tron подойдёт любой из двух форматов — <code>T…</code> "
        "(base58) или <code>41…</code> (hex). Адрес будет сохранён "
        "в канонической форме, чтобы платежи не терялись."
    ),
    "wallet.hint_bsc": (
        "Для BSC пришлите адрес вида <code>0x…</code> — 40 "
        "hex-символов. Регистр не важен: адрес будет сохранён "
        "в нижнем регистре, чтобы платежи не терялись."
    ),
    "wallet.hint_ton": (
        "Для TON подойдёт адрес в любой из двух форм — raw "
        "(<code>0:…</code>) или friendly (<code>EQ…</code>, "
        "<code>UQ…</code>). Адрес будет приведён к канонической форме, "
        "чтобы платежи не терялись."
    ),
    "wallet.hint_solana": (
        "Для Solana пришлите адрес в base58 — 32–44 символа. "
        "Адрес проверяется до сохранения, чтобы платежи не терялись."
    ),
    "wallet.choose_network": "Выберите сеть:",
    "wallet.choose_asset": "Сеть <b>{network}</b>. Выберите актив:",
    "wallet.network_unsupported": "Сеть {network} пока не поддерживается",
    "wallet.retry_address": "\n\nПришлите другой адрес или нажмите «Отмена».",
    "wallet.disabled": "Кошелёк отключён",
    # --- API-ключи -----------------------------------------------------
    "keys.empty": (
        "🔑 <b>API-ключи</b>\n\nПока ни одного. Ключ нужен, чтобы ваш бот "
        "создавал инвойсы через API."
    ),
    "keys.title": "🔑 <b>API-ключи</b>\n",
    "keys.item": (
        "{index}. <code>{prefix}…</code> — <b>{state}</b>\n"
        "   создан: {created}, использован: {used}"
    ),
    "keys.state_revoked": "отозван",
    "key.source_bot": "выдан в боте",
    "key.issued_alert": "Ключ выпущен",
    "key.revoked": "Ключ отозван",
    "keys.state_active": "активен",
    "keys.used_never": "не использовался",
    "keys.label": "   метка: {label}",
    "keys.footer": (
        "\n<i>Полное значение ключа показывается только один раз — при выпуске. "
        "В базе лежит только его хеш.</i>"
    ),
    "key.issued_title": "🔑 <b>API-ключ выпущен</b>\n\n",
    "key.copy_now": (
        "⚠️ <b>Скопируйте сейчас.</b> Это единственный раз, когда ключ виден: "
        "в базе хранится только его хеш, восстановить невозможно.\n\n"
        "Запрос к API:"
    ),
    "key.request": (
        "<code>curl -X POST https://&lt;ваш-домен&gt;/v1/invoices \\\n"
        "  -H \"Authorization: Bearer {key}\" \\\n"
        "  -H \"Content-Type: application/json\" \\\n"
        "  -d '{{\"amount\":\"10.50\"}}'</code>"
    ),
    # --- Вебхук --------------------------------------------------------
    "webhook.title": "🔔 <b>Вебхук</b>\n",
    "webhook.url": "URL: <code>{url}</code>",
    "webhook.url_missing": "URL: <i>не задан — уведомления о платежах не доставляются</i>",
    "webhook.secret": "\nСекрет для проверки подписи:\n<code>{secret}</code>",
    "webhook.secret_set": "\nСекрет: <b>задан</b> (нажмите «Показать секрет», чтобы увидеть)",
    "webhook.secret_missing": "\nСекрет: <i>не создан</i>",
    "webhook.check": (
        "\nПроверка подписи:\n"
        "<code>HMAC-SHA256(secret, f\"{{t}}.{{body}}\")</code>,\n"
        "заголовок <code>X-Invora-Signature: t=…,v1=…</code>"
    ),
    "webhook.failed": (
        "\n⚠️ Не доставлено после всех попыток: <b>{failed}</b>\n"
        "<i>Нажмите «Повторить», чтобы отправить событие заново.</i>"
    ),
    "webhook.delivered": "\n✅ Доставлено событий: <b>{delivered}</b>",
    "hook.prompt": (
        "Пришлите <b>HTTPS</b>-адрес, на который отправлять события.\n\n"
        "Пример: <code>https://bot.example.com/invora/webhook</code>\n\n"
        "Адрес проверяется до сохранения: HTTP не подойдёт (события содержат\n"
        "суммы и номера счетов), и адрес во внутренней сети тоже."
    ),
    "hook.retry": "\n\nПришлите другой URL или нажмите «Отмена».",
    "hook.rotated": "Секрет сменён — обновите его в своём боте",
    "hook.secret_broken_alert": (
        "Секрет не читается: ключ шифрования сменился. "
        "Нажмите «Перевыпустить» — старый секрет восстановить нельзя."
    ),
    "hook.secret_missing_alert": "Секрет ещё не создан — укажите URL вебхука",
    "hook.disabled": "Доставка уведомлений отключена",
    "hook.requeued": "Доставка поставлена в очередь заново",
    "alert.bad_delivery": "Некорректный номер доставки",
    # --- Статистика ----------------------------------------------------
    "stats.title": "📊 <b>Статистика</b>\n",
    "stats.total": "Всего инвойсов: <b>{count}</b>",
    "stats.by_status": "  · {label}: {count}",
    "stats.paid_7d": "\nОплачено за 7 дней: <b>{count}</b>",
    "stats.volumes_title": "\n<b>Получено по активам</b>",
    "stats.volume_line": (
        "  · {network} {asset}: <b>{amount}</b> ({invoices} {short})"
    ),
    "stats.no_payments": "\n<i>Подтверждённых платежей пока нет.</i>",
    "stats.stars_title": "\n<b>Telegram Stars</b>",
    "stats.stars_received": "  · получено: <b>{stars}</b> ⭐ ({payments} платежей)",
    "stats.stars_refunded": "  · возвращено: {stars} ⭐",
    "stats.wallets": "\nКошельков активно: {count}",
    "stats.keys": "Ключей активно: {count}",
    "stats.unmatched": "Несопоставленных: {count}",
    # --- Несопоставленные ----------------------------------------------
    "unmatched.empty": (
        "✅ <b>Несопоставленные платежи</b>\n\nПусто. Все входящие переводы "
        "сопоставлены с инвойсами."
    ),
    "unmatched.title": "⚠️ <b>Несопоставленные платежи</b>\n",
    "unmatched.intro": (
        "Эти переводы пришли на ваши адреса, но их сумма не совпала ни с одним "
        "активным инвойсом — обычно потому, что плательщик округлил сумму. "
        "Деньги уже у вас: привяжите платёж к инвойсу вручную или оставьте как есть.\n"
    ),
    "unmatched.item": (
        "{header} — {amount} {asset}\n"
        "   от <code>{from_address}</code>\n"
        "   tx <code>{tx}</code>, блок {block}"
    ),
    "unmatched.native": (
        "{header} — {amount} {asset} ⚠️\n"
        "   <b>Это монета сети, а не токен.</b> Оплатой не считается, "
        "инвойс не закрыт. Вернуть перевод нельзя: ключей от адреса "
        "у сервиса нет.\n"
        "   от <code>{from_address}</code>\n"
        "   tx <code>{tx}</code>, блок {block}"
    ),
    "unmatched.comment": "   💬 <i>{comment}</i>",
    "bound.title": "✅ Перевод привязан\n\n",
    "bound.line": "Перевод <b>#{number}</b> → инвойс <code>{invoice}</code>\n",
    "bound.received": "Получено: <b>{received}</b> из {amount} {asset}\n",
    "bound.result": "Результат: {result}",
    "bound.kind_paid": "инвойс закрыт",
    "bound.kind_overpaid": "инвойс закрыт с переплатой",
    "bound.kind_partial": "зачислена частичная оплата",
    "bound.kind_none": "сумма не зачтена",
    # --- Платежи -------------------------------------------------------
    "payments.empty_recent": "💸 <b>Платежи</b>\n\nПодтверждённых платежей пока нет.",
    "payments.recent_title": "💸 <b>Последние платежи</b>\n",
    "payments.recent_item": (
        "· {amount} {asset} — <code>{invoice}</code>\n  tx <code>{tx}</code>"
    ),
    "payments.empty": (
        "💸 <b>Платежи</b>\n\nПлатежей пока нет.\n\n"
        "<i>Как только клиент оплатит счёт, платёж появится здесь, "
        "а ваш бот получит событие вебхука.</i>"
    ),
    "payments.title": "💸 <b>Платежи</b> — всего {total}, страница {page} из {pages}",
    "payments.item": (
        "{mark} <b>{amount} {asset}</b>{stamp}\n"
        "  счёт <code>{invoice}</code>, tx <code>{tx}</code>"
    ),
    "payments.reorg_warning": (
        "⚠️ <i>Перевод исчез из цепи (реорг). Товар по такому платежу "
        "надо отозвать.</i>"
    ),
    "payments.invoice_line": "<code>{invoice}</code> — {amount} {asset} ({status})",
    # --- Карточка счёта ------------------------------------------------
    "card.title": "🧾 <b>Счёт {number}</b>",
    "card.status": "Состояние: <b>{status}</b> — {hint}",
    "card.amount": "К оплате: <b>{amount} {asset}</b> ({network})",
    "card.received": "Получено: <b>{received}</b>",
    "card.overpaid": ", переплата {amount}",
    "card.address": "Адрес: <code>{address}</code>",
    "card.time_left": "Осталось: <b>{minutes} мин</b>",
    "card.expired": "Срок истёк — обновите состояние.",
    "card.transfer_found": (
        "Найден перевод: подтверждений <b>{confirmations}</b> из {required}"
    ),
    "card.confirmations": "Подтверждений: <b>{confirmations}</b> из {required}",
    "card.paid_at": "Оплачен: {stamp}",
    "card.transfers_title": "<b>Переводы</b>",
    "card.transfer_line": (
        "· {amount} {asset} — <code>{tx}</code>, подтверждений {confirmations}"
    ),
    "card.no_transfers": "<i>Переводов по этому счёту ещё не было.</i>",
    "cancel.title": "🚫 <b>Отменить счёт {number}?</b>\n\n",
    "cancel.amount": "К оплате: <b>{amount} {asset}</b> ({network})\n\n",
    "cancel.consequences": (
        "Что произойдёт: счёт перестанет ждать оплату, а занятая сумма "
        "вернётся в оборот — новый счёт сможет получить такой же хвост.\n"
        "Если клиент уже отправил перевод, отменять не нужно: платёж по "
        "отменённому счёту не зачтётся и попадёт в «Несопоставленные»."
    ),
    # --- Счёт из меню --------------------------------------------------
    "new_invoice.title": "➕ <b>Новый счёт</b>\n\n",
    "new_invoice.fields": "Сеть: <b>{network}</b>, актив: <b>{asset}</b>\n",
    "new_invoice.left": "Осталось ручных счетов: <b>{left}</b>\n\n",
    "new_invoice.ask": "Пришлите сумму — например <code>1.5</code> или <code>0,5</code>.\n\n",
    "new_invoice.note": (
        "<i>Счёт настоящий: он попадёт в статистику и учтётся в бесплатном "
        "лимите. Дальше откроется обычная карточка счёта — та же, что "
        "у платежей ваших клиентов, с обновлением и отменой.</i>"
    ),
    "new_invoice.no_wallets": (
        "➕ <b>Новый счёт</b>\n\n"
        "Счёт выставляется на ваш кошелёк — адрес, куда принимать оплату. "
        "Добавьте кошелёк и вернитесь сюда."
    ),
    "new_invoice.choose_network": "➕ <b>Новый счёт</b>\n\nВ какой сети выставить счёт?",
    "manual.exhausted": (
        "➕ <b>Новый счёт</b>\n\n"
        "Ручных счетов из меню больше нет: израсходованы все <b>{limit}</b>.\n\n"
        "Это ограничение инструмента, а не тарифа: счета из API не ограничены "
        "и работают как обычно. Если ручные счёты нужны ещё — напишите "
        "владельцу сервиса, предел поднимается настройкой."
    ),
    "manual.exhausted_short": "Ручные счета из меню израсходованы",
    "stars.rejected": (
        "⚠️ <b>Telegram отклонил счёт на звёзды</b>\n\n"
        "Причина от Telegram: <code>{reason}</code>\n\n"
        "Звёздный счёт выставляет сам Telegram, поэтому отказ — это про "
        "настройку бота, а не про наш сервис. Что проверить: в @BotFather "
        "у бота должны быть включены платежи (<b>Bot Settings → Payments</b>).\n\n"
        "<i>Оплата криптой от этого не зависит — она работает всегда.</i>"
    ),
    # --- Тариф и пакеты ------------------------------------------------
    "topup.ask_network": (
        "💳 <b>Оплата пакета «{title}»</b>\n\n"
        "{price} {currency} · {invoices} инвойсов\n\n"
        "В какой сети выставить счёт? Платить нужно в той же сети: "
        "перевод из другой по этому счёту не зачтётся."
    ),
    "tariff.title": "💎 <b>Тариф и баланс</b>",
    "tariff.plan": "Тариф: <b>{plan}</b>",
    "tariff.free": "Бесплатных инвойсов в этом месяце: <b>{left}</b> из {limit}",
    "tariff.price_after": "Дальше каждый счёт стоит <b>{price} {currency}</b>",
    "tariff.balance": "Баланс: <b>{balance} {currency}</b>",
    "tariff.blocked": "⛔️ <b>Выставлять счета нельзя: {reason}</b>",
    "tariff.refill": "Пополните баланс, чтобы продолжить.",
    "tariff.grace": (
        "⚠️ Бесплатные кончились, баланс исчерпан. Сервис продолжает "
        "работать до <b>{until}</b>, потом счета перестанут создаваться."
    ),
    "tariff.beyond_free": "Сверх бесплатных выставлено счетов: <b>{count}</b>",
    "tariff.movements_title": "<b>Движения баланса</b>",
    "tariff.movement_line": "· {sign}{amount} {currency} — {description}",
    "tariff.packages_title": "<b>Пакеты инвойсов</b>",
    "tariff.package_line": (
        "· <b>{title}</b> — {invoices} инвойсов за <b>{price} {currency}</b>{stars}"
    ),
    "tariff.per_invoice": "   это {price} {currency} за инвойс",
    "tariff.footer": "<i>Купленный пакет начисляется на баланс сразу после оплаты.</i>",
    "tariff.stars_suffix": ", {stars} ⭐",
    "topup.invoice": (
        "🧾 <b>Оплата пакета «{title}»</b>\n\n"
        "Сумма: <b>{amount} {asset}</b>\n"
        "Сеть: <b>{network}</b>\n"
        "Счёт: <code>{invoice}</code>\n\n"
        "Отправьте <b>ровно эту сумму</b> — по «хвосту» платёж находит ваш счёт. "
        "Если округлить, деньги придут, но зачислятся вручную.\n\n"
        "<i>Пакет: {invoices} инвойсов за {price} {currency}.</i>"
    ),
    "topup.address": "Адрес: <code>{address}</code>",
    "link.fallback": (
        "\n\n⚠️ <b>Если кнопка кошелька не открылась</b> — не страшно: "
        "адрес и сумма есть в этом сообщении выше, скопируйте их вручную. "
        "Платёж найдётся по сумме, а кнопки лишь экономят два шага."
    ),
    # --- Витрина и таблицы на страницах --------------------------------
    # Эти строки рождает Python при рендере страницы. Язык берётся из того же
    # каталога, что у бота: иначе английская вёрстка показывала бы русские
    # «счетов» и «за счёт», потому что они приходят не из файла страницы.
    "landing.beta": (
        "Первым подключившимся — пакет «Старт» в подарок: 500 счетов. "
        "Просим взамен одно: сказать, что не работает."
    ),
    "landing.pkg_size": "{invoices} счетов",
    "landing.pkg_per_invoice": "{price} USDT за счёт",
    "landing.pkg_stars": "или {stars} ⭐",
    "landing.net_enabled": "включена",
    "landing.net_disabled": "выключена",
    "landing.net_live": "проверена живыми платежами",
    "landing.net_ready": "код готов, живых платежей не проводили",
    "landing.net_stars_off": "не проводим",
    "landing.net_stars_note": "звёзды принимает ваш бот, а мы их учитываем",
    "btn.wallet_open": "💳 Открыть в {wallet}",
    # Кнопка через редирект должна ЗАМЕТНО отличаться от кнопки-приложения:
    # четыре одинаковые подписи в одном экране путают человека. Другой значок
    # и слово «переход» говорят прямо: это другой способ, и он может не сработать.
    "btn.wallet_redirect": "🔗 {wallet} — переход по ссылке",
    "btn.support": "🆘 Поддержка",
    # --- Поддержка -------------------------------------------------------
    # Обещание «отвечает человек» было на главной странице, а в боте не было
    # ничего: сообщение мерчанта молча повисало. Теперь есть поток
    # «обращение → владелец → ответ».
    "support.ask": (
        "🆘 <b>Поддержка</b>\n\n"
        "Напишите сообщение — оно уйдёт владельцу сервиса, и ответ придёт "
        "сюда же.\n\n"
        "<i>Опишите, что отправили и что получили в ответ: так разберёмся "
        "быстрее.</i>"
    ),
    "support.owner": (
        "🆘 <b>Обращение мерчанта</b>\n\n"
        "От: {title} (id {identifier})\n\n{text}\n\n"
        "<i>Ответьте на это сообщение — ответ уйдёт мерчанту.</i>"
    ),
    "support.sent": "✅ <b>Обращение отправлено</b>\n\nОтвет придёт в этот чат.",
    "support.unavailable": (
        "⚠️ <b>Поддержка недоступна</b>\n\n"
        "Получатель обращений не настроен, поэтому сообщение не ушло. "
        "Напишите владельцу сервиса другим способом."
    ),
    "support.reply_delivered": "💬 <b>Ответ поддержки</b>\n\n{text}",
    "support.reply_sent": "✅ Ответ отправлен мерчанту.",
    "support.reply_unknown": (
        "Не понял, кому отвечать: это не ответ на обращение. "
        "Ответьте на сообщение с обращением, и я доставлю ответ."
    ),
    "support.reply_failed": (
        "⚠️ Ответ не доставлен: мерчант мог заблокировать бота."
    ),
    "package.granted": (
        "✅ <b>Пакет «{title}» начислен</b>\n\n"
        "Инвойсов в пакете: <b>{invoices}</b>\n"
        "Баланс: <b>{balance} {currency}</b>\n\n"
        "Списание идёт автоматически после исчерпания бесплатных."
    ),
    # --- Тестовый платёж -----------------------------------------------
    "demo.invoice": (
        "🧪 <b>Тестовый платёж</b>\n\n"
        "{network_line}"
        "Проверим весь путь целиком: вы отправите минимальную сумму себе же, "
        "а сервис её найдёт, подтвердит и покажет.\n\n"
        "Отправьте ровно <b>{amount} {asset}</b>\n"
        "на адрес\n<code>{address}</code>\n\n"
        "Счёт: <code>{invoice}</code>, действует 30 минут.\n\n"
        "<i>«Хвост» суммы обязателен: именно по нему платёж связывается "
        "с этим счётом. Округлите — и он попадёт в несопоставленные.</i>\n\n"
        "После отправки нажмите «Проверить»."
    ),
    "demo.network_line": "Сеть: <b>{network}</b>\n\n",
    "demo.success": (
        "✅ <b>Платёж прошёл весь путь</b>\n\n"
        "Счёт <code>{invoice}</code> оплачен, подтверждения собраны, событие "
        "вебхука поставлено в очередь.\n\n"
        "Значит, работает: кошелёк принимает, индексер видит, сопоставление "
        "находит, подтверждения считаются.\n\n"
        "Дальше — встроить вызов в своего бота. Готовый пример: раздел "
        "«Помощь» → «Пример кода»."
    ),
    # --- Пример кода ---------------------------------------------------
    "code.title": "📋 <b>Пример кода</b>\n\n",
    "code.curl_title": "<b>1. Из терминала (проверить за минуту)</b>\n",
    "code.curl": (
        "<pre>curl -X POST {api}/v1/invoices \\\n"
        "  -H \"Authorization: Bearer ВАШ_КЛЮЧ\" \\\n"
        "  -H \"Content-Type: application/json\" \\\n"
        "  -d '{{\"amount\": \"10.00\", \"asset\": \"USDT\",\n"
        "       \"network\": \"tron\", \"ttl_seconds\": 1800}}'</pre>\n"
    ),
    "code.curl_note": (
        "В ответе придёт <code>amount</code> с «хвостом» и адрес. Покажите "
        "эту сумму покупателю — он должен отправить ровно её.\n\n"
    ),
    "code.aiogram_title": "<b>2. В боте на aiogram</b>\n",
    "code.aiogram": (
        "<pre>import httpx\n\n"
        "async def create_payment(amount: str) -> dict:\n"
        "    async with httpx.AsyncClient() as client:\n"
        "        response = await client.post(\n"
        "            \"{api}/v1/invoices\",\n"
        "            headers={{\"Authorization\": f\"Bearer {{API_KEY}}\"}},\n"
        "            json={{\"amount\": amount, \"asset\": \"USDT\",\n"
        "                  \"network\": \"tron\"}},\n"
        "            timeout=15,\n"
        "        )\n"
        "        response.raise_for_status()\n"
        "        return response.json()</pre>\n"
    ),
    "code.webhook_title": "<b>3. Событие вебхука</b>\n",
    "code.webhook_note": (
        "Когда платёж подтверждён, придёт <code>payment.confirmed</code> "
        "с заголовком <code>X-Invora-Signature</code>. Проверяйте подпись "
        "и выдавайте товар только по этому событию."
    ),
    # --- Короткие ответы на нажатия ------------------------------------
    "alert.unavailable": "Недоступно",
    "alert.not_cancellable": "Этот счёт отменить нельзя",
    "alert.wallet_not_found": "Кошелёк не найден",
    "alert.wallet_needed": "Сначала добавьте кошелёк",
    "alert.invoice_not_found": "Счёт не найден",
    "alert.stars_not_configured": "Оплата звёздами не настроена",
    "alert.stars_package_absent": "Этот пакет звёздами не продаётся",
    "alert.unknown_package": "Этот пакет больше не продаётся",
    "alert.cancelled": "Отменено",
    "alert.session_expired": "Сессия устарела, откройте раздел заново.",
    "alert.session_expired_start": "Сессия устарела, начните заново.",
    "alert.bad_choice": "Некорректный выбор",
    "alert.package_gone": "Такого пакета больше нет",
    "alert.crypto_not_configured": (
        "Оплата криптой не настроена: добавьте наш адрес приёма в пульте"
    ),
    "alert.bad_action": "Некорректное действие",
    "alert.network_not_configured": "В этой сети приём не настроен",
    "alert.bad_transfer": "Некорректный номер перевода",
    "tariff.credited": "Начислено",
    "amount.hint": (
        "Сумму нужно прислать числом: например <code>1.5</code> или "
        "<code>0,5</code>.\n\n"
        "Ограничение одно: знаков после запятой не больше, чем у актива "
        "(у USDT — шесть)."
    ),
    "pay.cancel_too_late": (
        "Отменить можно только счёт, который ждёт оплату: обновите карточку"
    ),
    "pay.cancelled": "Счёт отменён",
    "pay.find_prompt": (
        "🔍 <b>Поиск счёта</b>\n\n"
        "Пришлите номер счёта — тот, что видит покупатель."
    ),
    "pay.find_retry": "\n\nПришлите другой номер или нажмите «Отмена».",
    "demo.need_wallet": (
        "🧪 <b>Тестовый платёж</b>\n\n"
        "Для проверки нужен кошелёк: платить вы будете сами себе, на свой "
        "адрес. Добавьте кошелёк и вернитесь сюда."
    ),
    "demo.choose_network": (
        "🧪 <b>Тестовый платёж</b>\n\n"
        "В какой сети проверить? Платёж вы отправите сами себе, на свой "
        "адрес в выбранной сети."
    ),
    "demo.paid": "Оплачено",
    "demo.not_paid": "Пока не оплачен",
    "stars.not_credited": (
        "⚠️ <b>Платёж не зачтён</b>\n\n{reason}\n\n"
        "Напишите владельцу сервиса: платёж опознаётся по номеру "
        "<code>{charge}</code>"
    ),
    "stars.invoice_title": "Пакет «{title}»",
    "stars.invoice_description": "{invoices} инвойсов Invora за {price} {currency}",
    "stars.problem_title": "название счёта: {length} знаков, допустимо до {limit}",
    "stars.problem_description": "описание счёта: {length} знаков, допустимо до {limit}",
    "stars.problem_payload": "номер счёта: {length} байт, допустимо до {limit}",
    "stars.problem_no_stars": "у пакета не задана цена в звёздах",
    "stars.invalid_alert": "Счёт не выставлен: {problem}",
    "stars.rejected_alert": "Telegram отклонил счёт: {reason}",
    "unm.prompt": (
        "Пришлите <b>ID инвойса</b>, к которому отнести этот перевод.\n\n"
        "ID — это значение <code>public_id</code> из ответа API при создании "
        "инвойса."
    ),
    "unm.card": "Перевод <b>#{number}</b>.\n\n{prompt}",
    "unm.retry": "\n\nПришлите другой ID инвойса или нажмите «Отмена».",
    "alert.suspended": "⛔️ Доступ к сервису приостановлен.",
    "alert.pending": (
        "🕓 <b>Заявка на проверке</b>\n\n"
        "Мы посмотрим, что за бот и какой поток платежей, и включим доступ. "
        "Ответ придёт в этот чат — заново писать не нужно.\n\n"
        "<i>Обычно это занимает меньше суток по рабочим дням.</i>"
    ),
    "alert.pending_short": "Заявка на проверке: доступ откроется после одобрения",
    "alert.suspended_short": "Доступ приостановлен",
    "alert.wallet_gone": "Кошелёк больше не доступен — начните заново.",
    "alert.internal_error": "Внутренняя ошибка, попробуйте ещё раз",
    "error.prefix": "⚠️ {message}",
    # --- Отказы сервисов -----------------------------------------------
    # Эти сообщения бот показывает в чате дословно (`texts.error_text`),
    # поэтому они тоже интерфейс, а не служебная диагностика. Диагностики
    # здесь нет намеренно: «нет ответа от узла» мерчанту говорит «сервис
    # сломался» там, где сломалась наша сторона, и чинить ему нечего.
    "err.wallet.not_found": "кошелёк не найден",
    "err.wallet.exists": "такой кошелёк уже добавлен",
    "err.wallet.limit": "достигнут потолок активных кошельков для {asset}: {limit}",
    "err.wallet.invoices_open": (
        "на кошельке {count} активных инвойсов: дождитесь их закрытия"
    ),
    "err.wallet.hd_unsupported": (
        "HD-режим ещё не реализован: укажите обычный адрес, "
        "атрибуция пойдёт по уникальной сумме"
    ),
    "err.wallet.asset_unverified": (
        "актив {asset} ещё не проверен и не может использоваться"
    ),
    "err.address.rejected": "адрес не принят: {reason}",
    "err.key.not_found": "ключ не найден",
    "err.key.revoked": "ключ уже отозван",
    "err.key.limit": "достигнут потолок активных ключей ({limit}): отзовите ненужные",
    "err.hook.rejected": "URL вебхука отклонён: {reason}",
    "err.transfer.not_found": "перевод не найден",
    "err.transfer.bound": "этот перевод уже привязан",
    "err.transfer.wallet_missing": "кошелёк перевода не найден",
    "err.transfer.network_mismatch": (
        "перевод и инвойс относятся к разным сетям или активам: "
        "{transfer} против {invoice}"
    ),
    "err.invoice.not_found": "инвойс не найден",
    "err.invoice.not_cancellable": (
        "счёт в состоянии {status} отменить нельзя: "
        "по нему уже есть платёж или он закрыт"
    ),
    "err.invoice.partial_cancel": (
        "по счёту уже получена часть суммы: отмена потеряла бы связь "
        "с платежом, разберите его вручную"
    ),
    "err.invoice.not_found_by_number": "инвойс с таким номером не найден",
    "err.invoice.not_found_for_merchant": "инвойс {number} не найден у этого мерчанта",
    "err.billing.blocked": (
        "выставить счёт нельзя: {reason}. Пополните баланс — "
        "раздел «Тариф и баланс»."
    ),
    "err.billing.not_stars": "платёж не в звёздах, а в {currency}: начислить нельзя",
    "err.billing.amount_mismatch": (
        "уплачено {paid} звёзд вместо {expected}: пакет не начислен, "
        "разберитесь с платежом"
    ),
    "err.billing.crypto_not_configured": (
        "оплата криптой в сети {network} не настроена: владельцу сервиса "
        "нужно добавить наш адрес приёма в пульте (раздел «Наши адреса»)"
    ),
    "err.billing.not_confirmed": "оплата ещё не подтверждена",
    "err.billing.received_mismatch": (
        "получено {received} вместо {expected}: пакет не начислен, "
        "нужно разобрать платёж"
    ),
    "err.billing.already_granted": "пакет по этому платежу уже начислен",
    # --- Записи, которые сохраняются и показываются потом ------------------
    # Причина отказа и описание движения ложатся в базу, а показываются позже
    # на экране «Тариф и баланс» и в пульте. Язык берётся у мерчанта
    # (см. `i18n.recipient`): собрать их «сейчас и навсегда» на языке того,
    # кто нажал кнопку, значило бы показать их потом не на том языке.
    "billing.reason.suspended": "аккаунт приостановлен",
    "billing.reason.free_used": "бесплатные инвойсы исчерпаны",
    "billing.reason.balance_expired": "баланс исчерпан, срок пополнения вышел",
    "ledger.charge": "счёт {invoice}",
    "ledger.package": "пакет «{title}» ({invoices} инвойсов): {note}",
    "ledger.stars": "{reference} пакет «{title}»",
    "ledger.topup": "оплата по счёту {invoice}",
    "ledger.transfer": "{network}: перевод {reference}",
    "adm.audit.was": "было: {status}",
    "adm.audit.credited": "начислено {amount}, {note}",
    "adm.audit.bound": "к инвойсу {invoice} ({kind})",
    "adm.audit.requeued": "{event} для мерчанта {merchant}",
    "adm.audit.approved": "заявка на модерацию одобрена",
    "adm.audit.rejected": "заявка отклонена: {reason}",
    "adm.vault.adapters_failed": "сети не собрались: {reason}",
    # --- Ошибки доставки вебхука ------------------------------------------
    # Записываются в доставку и показываются потом: в пульте и в уведомлении
    # мерчанту. Текст сохраняется на языке мерчанта (см. `i18n.recipient`).
    "hook.error.url": "URL отклонён: {reason}",
    "hook.error.rejected": "получатель ответил {status}, повтор не нужен",
    "hook.error.status": "получатель ответил {status}",
    "hook.error.network": "сетевая ошибка: {kind}: {reason}",
    "hook.error.attempts": "исчерпаны попытки доставки",
    "hook.error.merchant_missing": "мерчант не найден",
    "hook.error.no_url": "у мерчанта не задан webhook_url",
    "hook.error.no_secret": "у мерчанта нет webhook-секрета",
    "hook.error.secret": "секрет не расшифрован: {reason}",
    "err.delivery.not_found": "доставка не найдена",
    "err.delivery.not_failed": (
        "повторить можно только проваленную доставку, текущий статус — {status}"
    ),
    "err.delivery.merchant_missing": "мерчант доставки не найден",
    "err.asset.unknown": (
        "актив {network}:{symbol} не зарегистрирован. Известные: {known}"
    ),
    "err.network.unsupported": "сеть {network} не поддерживается. Доступные: {known}",
    "err.network.unsupported_short": "сеть {network} не поддерживается",
    "err.topic.length": "topic должен быть 32 байта, получено {length}",
    "err.topic.not_hex": "topic не hex: {topic}",
    "err.vault.address_not_found": "адрес не найден",
    "err.vault.address_exists": "адрес уже добавлен",
    "err.vault.address_unparsed": "адрес не разобран: {reason}",
    "err.vault.transfer_credited": "этот перевод уже зачислен",
    # --- Проверка URL вебхука ---------------------------------------------
    # Мерчант вводит адрес и должен понять, что не так: эти сообщения
    # показываются как «URL вебхука отклонён: …».
    "err.url.length": "URL пустой или длиннее {limit} символов",
    "err.url.scheme": "разрешён только {expected}, получено {actual}",
    "err.url.no_scheme": "без схемы",
    "err.url.no_host": "в URL нет имени хоста",
    "err.url.credentials": "учётные данные в URL вебхука запрещены",
    "err.url.service_host": "служебный хост запрещён: {host}",
    "err.url.forbidden_target": "адрес назначения запрещён: {host}",
    "err.url.resolve_failed": "не удалось разрешить имя {host}: {reason}",
    "err.url.no_address": "имя {host} не разрешается ни в один адрес",
    "err.url.forbidden_addresses": (
        "хост {host} указывает на запрещённые адреса: {addresses}"
    ),
    # --- Проверка адреса -------------------------------------------------
    # Мерчант присылает адрес и должен понять, что исправить: эти сообщения
    # показываются в чате через «адрес не принят: …». Диагностика разбора
    # (неожиданный ответ узла, «topic не hex») сюда не входит — она в журнале.
    "err.address.empty": "пустой адрес",
    "err.address.empty_solana": "пустой адрес Solana",
    "err.address.evm_length": (
        "адрес EVM должен содержать {expected} hex-символов, получено {length}"
    ),
    "err.address.not_hex": "не hex-адрес: {address}",
    "err.address.solana_char": "символ {char} не из base58",
    "err.address.solana_length": (
        "адрес Solana должен быть 32 байта, получено {length}: {address}"
    ),
    "err.address.tron_char": "недопустимый символ base58: {char}",
    "err.address.tron_short": "слишком короткий base58check: {value}",
    "err.address.tron_checksum": "неверная контрольная сумма адреса: {value}",
    "err.address.tron_format": "не похоже на адрес Tron: {address}",
    "err.address.tron_prefix": (
        "hex-адрес Tron должен начинаться с 41, получено {prefix}"
    ),
    "err.address.tron_unknown": "нераспознанный формат адреса Tron: {address}",
    "err.address.ton_not_raw": "не raw-адрес TON: {address}",
    "err.address.ton_workchain": "workchain вне диапазона: {workchain}",
    "err.address.ton_friendly_length": (
        "friendly-адрес TON длиной {expected} символов, получено {length}"
    ),
    "err.address.ton_not_base64": "адрес не base64url: {address}",
    "err.address.ton_payload": (
        "friendly-адрес должен быть 36 байт, получено {length}"
    ),
    "err.address.ton_checksum": (
        "неверная контрольная сумма адреса (ожидалось {expected}, "
        "получено {actual}): вероятна опечатка"
    ),
    # --- Сообщения воркеров мерчанту -----------------------------------
    # Их отправляет не бот, а фоновый цикл: языка апдейта там нет, поэтому
    # берётся тот, что запомнен у мерчанта (см. `merchants.language`).
    "notify.webhook_failed": (
        "⚠️ <b>Уведомление о платеже не доставлено</b>\n\n"
        "Событие: <code>{event}</code>\n"
        "URL: <code>{url}</code>\n"
        "Попыток: {attempts}\n"
        "Последняя ошибка: {error}\n\n"
        "Проверьте, что ваш вебхук доступен и отвечает 200. Пока доставка "
        "не работает, ваш бот не узнает о новых платежах — статусы всегда "
        "можно посмотреть через API."
    ),
    "notify.error_unknown": "неизвестна",
    # --- Тревоги владельцу сервиса ---------------------------------------
    # Это сообщения ОПЕРАТОРУ, а не мерчанту, и язык у них берётся из того,
    # что запомнено у владельца, а при неизвестном — русский: на русском
    # написаны и журналы сервиса, то есть рабочий язык оператора.
    "alert.owner.cursor_jump": (
        "{network}: чтение цепи отстало, курсор подтянут к вершине. "
        "Пропущено {skipped} единиц (курсор {from_block} → {to_block}). "
        "Проверьте поступления по неоплаченным счетам вручную — платёж мог "
        "попасть в пропущенное окно"
    ),
    "alert.owner.lag": (
        "{network}: чтение цепи не догоняет вершину. Отставание {lag} единиц "
        "(курсор {cursor}, вершина {head}). Платежи находятся с задержкой"
    ),
    "alert.owner.reorg": (
        "{network}: откат блока на высоте {height}. Инвойс #{invoice} "
        "(«{merchant}») откатан, мерчанту отправлено событие payment.reverted. "
        "Товар мог быть уже выдан — стоит связаться с мерчантом"
    ),
    "alert.owner.webhook_failed": (
        "вебхук не доставлен: событие {event} для «{merchant}» (id {identifier}) "
        "отклонён {attempts} раз. Последняя ошибка: {error}. Продавец уведомлён, "
        "но причина системная — стоит посмотреть адрес и подпись"
    ),
    # --- Админ-пульт: кнопки -------------------------------------------
    "adm.merchants": "👥 Мерчанты",
    "adm.invoices": "🧾 Платежи",
    "adm.unmatched": "⚠️ Несопоставленные",
    "adm.queue": "📤 Очередь",
    "adm.vault": "💼 Наши адреса",
    "adm.networks": "⛓ Сети",
    "adm.backup": "💾 Сделать копию",
    "adm.backup_running": "Собираю копию…",
    "adm.backup_done": "Копия: {summary}",
    "adm.backup_failed": "⚠️ Копия не сделана: {reason}",
    "adm.refresh": "🔄 Обновить",
    "adm.journal": "🕓 Журнал",
    "adm.to_menu": "🏠 В меню",
    "adm.to_console": "🏠 Пульт",
    "adm.find_by_number": "🔍 По номеру",
    "adm.bind_to_invoice": "🔗 Привязать к инвойсу",
    "adm.to_list": "◀️ К списку",
    "adm.to_merchant": "◀️ К мерчанту",
    "adm.to_addresses": "◀️ К адресам",
    "adm.cancel": "Отмена",
    "adm.requeue": "🔁 Повторить #{number} ({event})",
    "adm.package_choice": "{title} · {invoices} инвойсов · {price} {currency}",
    "adm.suspend": "⏸ Приостановить",
    "adm.resume": "▶️ Возобновить",
    "adm.credit": "💳 Начислить пакет",
    "adm.confirm_suspend": "⏸ Да, приостановить",
    "adm.confirm_resume": "▶️ Да, возобновить",
    "adm.check_chains": "🔄 Проверить цепи",
    "adm.check_again": "🔄 Проверить снова",
    "adm.remember_address": "➕ Запомнить адрес",
    "adm.refresh_balances": "🔄 Обновить балансы",
    "adm.credit_transfer": "💳 Зачислить {amount} ({hash}…)",
    "adm.forget": "🗑 Убрать из памяти",
    "adm.vault_row": "{network} · {title}",
    "adm.unmatched_row": "#{number} · {amount} · {title}",
    # --- Админ-пульт: сводка -------------------------------------------
    "adm.menu.title": "🛠 <b>Пульт Invora</b>",
    "adm.menu.merchants": (
        "👥 Мерчантов: <b>{total}</b> "
        "(активных {active}, приостановлено {suspended})"
    ),
    "adm.menu.wallets": "👛 Кошельков активно: <b>{count}</b>",
    "adm.menu.invoices": (
        "🧾 Инвойсов в работе: <b>{pending}</b>, оплачено всего: <b>{paid}</b>"
    ),
    "adm.menu.paid": "📈 Оплачено за сутки: <b>{day}</b>, за неделю: {week}",
    "adm.menu.volume_title": "💰 <b>Оборот за сутки</b>",
    "adm.menu.volume_line": "   • {amount} {asset} ({network}) — {invoices} {short}",
    "adm.menu.volume_empty": "💰 Оборот за сутки: пусто",
    "adm.menu.unmatched": "⚠️ Несопоставленных: <b>{count}</b>",
    "adm.menu.unmatched_none": "⚠️ Несопоставленных: нет",
    "adm.menu.deliveries": "📤 Доставок: в очереди {pending}, с ошибкой <b>{failed}</b>",
    "adm.menu.cursors_title": "⛓ <b>Курсоры сетей</b>",
    "adm.menu.cursor_line": "   • {network}: {cursor} ({moment})",
    "adm.menu.no_networks": "⛓ Ни одна сеть ещё не читалась",
    "adm.menu.actions_title": "🕓 <b>Последние действия</b>",
    "adm.menu.action_line": "   • {action} {target}",
    # --- Админ-пульт: сети ---------------------------------------------
    "adm.networks.title": "⛓ <b>Сети</b>",
    "adm.networks.none_enabled": "⛓ <b>Сети</b>\n\nНи одна сеть не включена.",
    "adm.networks.no_cursor": (
        "{mark} <b>{network}</b>: курсора нет, чтение не начиналось{tail}"
    ),
    "adm.networks.head_ok": ", вершина цепи {head}",
    "adm.networks.head_failed": ", вершину получить НЕ УДАЛОСЬ",
    "adm.networks.state": (
        "{mark} <b>{network}</b>: курсор {cursor}{lag}\n   обновлён {moment}"
    ),
    "adm.networks.lag": ", отставание <b>{lag}</b>",
    "adm.networks.lag_unknown": ", вершину получить не удалось",
    "adm.networks.polling": "Опрашиваю сети…",
    # --- Админ-пульт: мерчанты -----------------------------------------
    "adm.merchants.empty": "👥 <b>Мерчанты</b>\n\nПока ни одного.",
    "adm.merchants.title": (
        "👥 <b>Мерчанты</b> — всего {total}, страница {page} из {pages}"
    ),
    "adm.merchants.item": (
        "{mark} <b>{title}</b>\n"
        "   <code>{telegram_id}</code> · {plan} · "
        "кошельков {wallets}, инвойсов {invoices} (оплачено {paid})"
    ),
    "adm.merchant.unnamed": "без имени",
    "adm.merchant.title": "👤 <b>{title}</b>",
    "adm.merchant.telegram": "Telegram: <code>{telegram_id}</code>",
    "adm.merchant.state": "Состояние: {status} · тариф: {plan}",
    "adm.merchant.created": "Подключён: {moment}",
    "adm.merchant.wallets": "👛 Кошельков: {count}",
    "adm.merchant.wallet_line": "   {mark} {network}/{asset} <code>{address}</code>",
    "adm.merchant.invoices": "🧾 Инвойсов: {total}, оплачено: {paid}",
    "adm.merchant.unmatched": "⚠️ Несопоставленных: {count}",
    "adm.merchant.balance": "💳 Баланс: <b>{amount} {currency}</b>",
    "adm.merchant.ledger_title": "💳 <b>Движения баланса</b>",
    "adm.merchant.ledger_line": "   • {kind} {sign}{amount} {currency} — {moment}",
    "adm.merchant.actions_title": "🕓 <b>Действия по нему</b>",
    "adm.merchant.action_line": "   • {action} — {moment}",
    "adm.merchant.not_found": "Мерчант не найден",
    # --- Админ-пульт: подтверждение опасного действия -------------------
    "adm.confirm.suspend_question": "Приостановить?",
    "adm.confirm.resume_question": "Возобновить?",
    "adm.confirm.suspend_consequence": (
        "Мерчант перестанет пользоваться ботом, а API вернёт отказ.\n"
        "<b>Уже оплаченные инвойсы это не затрагивает</b>: деньги, которые "
        "уже в пути, дойдут, и уведомления по ним уйдут."
    ),
    "adm.confirm.resume_consequence": "Доступ вернётся сразу, данные не менялись.",
    "adm.confirm.body": (
        "⚠️ <b>{question}</b>\n\n"
        "Мерчант: <b>{title}</b> (<code>{telegram_id}</code>)\n\n"
        "{consequence}\n\n"
        "Действие попадёт в журнал пульта."
    ),
    "adm.status.done": "Готово",
    # --- Админ-пульт: очередь заявок на модерацию -----------------------
    # Новая заявка — это человек, который не может пользоваться сервисом,
    # пока её не разберут. Счётчик в кнопке меню существует ровно затем,
    # чтобы об этом не забыть: экран, до которого надо догадаться дойти,
    # не напоминает ни о чём.
    "adm.pending": "👥 Заявки ({count})",
    "adm.pending.empty": "👥 <b>Заявки на модерацию</b>\n\nЗаявок нет.",
    "adm.pending.title": (
        "👥 <b>Заявки на модерацию</b> — всего {total}, страница {page} из {pages}"
    ),
    "adm.pending.item": (
        "<b>#{number}</b> · {title}\n"
        "   <code>{telegram_id}</code> · заявка создана {moment}"
    ),
    # Номер в подписи кнопки обязателен: две одинаковые «Одобрить» подряд
    # не дают понять, кого именно одобряешь.
    "adm.pending.approve": "✅ Одобрить #{number}",
    "adm.pending.reject": "⛔️ Отклонить #{number}",
    "adm.pending.not_found": "Заявка не найдена",
    "adm.pending.already": "Заявка уже разобрана",
    "adm.pending.approved": "Одобрено",
    "adm.pending.rejected_note": (
        "✅ Заявка <b>#{number}</b> отклонена, причина отправлена мерчанту."
    ),
    "adm.pending.ask_reason": (
        "⛔️ <b>Отклонение заявки</b>\n\n"
        "Мерчант: <b>{title}</b> (<code>{telegram_id}</code>)\n\n"
        "Пришлите причину отказа. Она уйдёт мерчанту и попадёт в журнал: "
        "без причины отказ необъясним и человек не поймёт, что исправить."
    ),
    "adm.pending.reason_empty": (
        "Причина не может быть пустой. Пришлите текст — без него отказ "
        "необъясним."
    ),
    # Решение по заявке читает МЕРЧАНТ, поэтому текст берётся на его языке
    # (см. `i18n.recipient`), а не на языке владельца сервиса.
    "moderation.approved": (
        "✅ <b>Заявка одобрена</b>\n\n"
        "Владелец сервиса открыл вам доступ. Можно начинать: добавьте кошелёк "
        "и выставьте первый счёт."
    ),
    "moderation.rejected": (
        "⛔️ <b>Заявка отклонена</b>\n\n"
        "Причина: {reason}"
    ),
    # --- Админ-пульт: инвойсы ------------------------------------------
    "adm.invoices.empty": "🧾 <b>Инвойсы</b>\n\nПока ни одного.",
    "adm.invoices.title": "🧾 <b>Инвойсы</b> — всего {total}, страница {page} из {pages}",
    "adm.invoices.item": (
        "{mark} <code>{invoice}</code> — {amount} {asset} ({network})\n"
        "   {owner} · получено {received} · {status} · {moment}"
    ),
    "adm.invoice.not_found": "Инвойс с таким номером не найден.",
    "adm.invoice.find_prompt": (
        "🔍 <b>Поиск инвойса</b>\n\n"
        "Пришлите номер инвойса — тот, что видит мерчант."
    ),
    # --- Админ-пульт: несопоставленные ---------------------------------
    "adm.unmatched.empty": (
        "⚠️ <b>Несопоставленные</b>\n\nПусто: все входящие переводы разобраны."
    ),
    "adm.unmatched.title": (
        "⚠️ <b>Несопоставленные</b> — всего {total}, страница {page} из {pages}"
    ),
    "adm.unmatched.intro": (
        "<i>Деньги на адресах мерчантов. Привязка зачисляет их на инвойс.</i>"
    ),
    "adm.unmatched.item": (
        "<b>#{number}</b> — {amount} {asset} ({network})\n   {owner} · {moment}"
    ),
    "adm.unmatched.comment": "\n   💬 <i>{comment}</i>",
    "adm.unmatched.card_title": "⚠️ <b>Перевод #{number}</b>",
    "adm.unmatched.merchant": "Мерчант: <b>{title}</b>",
    "adm.unmatched.amount": "Сумма: <b>{amount} {asset}</b> ({network})",
    "adm.unmatched.from": "От: <code>{address}</code>",
    "adm.unmatched.tx": "tx: <code>{tx}</code>, блок {block}",
    "adm.unmatched.when": "Когда: {moment}",
    "adm.unmatched.payer_wrote": "💬 Плательщик написал: <i>{comment}</i>",
    "adm.unmatched.bind_hint": (
        "Пришлите номер инвойса этого же мерчанта, чтобы зачислить перевод."
    ),
    "adm.unmatched.await_invoice": "\n\n🔗 Жду номер инвойса этого же мерчанта.",
    "adm.unmatched.bind_retry": "{error}\n\nПришлите другой номер или нажмите «Отмена».",
    "adm.unmatched.bound": (
        "✅ Перевод <b>#{number}</b> зачислен на инвойс <code>{invoice}</code> ({kind})."
    ),
    "adm.unmatched.not_found": "Перевод не найден",
    # --- Админ-пульт: очередь вебхуков ---------------------------------
    "adm.queue.title": "📤 <b>Очередь вебхуков</b>",
    "adm.queue.pending": "В очереди: <b>{count}</b>",
    "adm.queue.delivered": "Доставлено: {count}",
    "adm.queue.failed": "С ошибкой: <b>{count}</b>",
    "adm.queue.oldest": "Самая старая в очереди: {moment}",
    "adm.queue.errors_title": "❌ <b>Последние ошибки</b>",
    "adm.queue.status_code": "код {code}",
    "adm.queue.no_reason": "причина не записана",
    "adm.queue.error_line": "• <code>{event}</code> — {owner}\n   попыток {attempt}, {reason}",
    "adm.queue.no_errors": "Ошибок нет.",
    "adm.queue.requeued": "Поставлено в очередь заново",
    # --- Админ-пульт: наши адреса --------------------------------------
    "adm.vault.title": "💼 <b>Наши адреса</b>",
    "adm.vault.business_title": "<b>Учтённый доход бизнеса</b>",
    "adm.vault.business_line": "   • {amount} {currency}",
    "adm.vault.empty": (
        "Пока ни одного адреса. Добавьте адрес приёма своих платежей — "
        "и баланс будет виден здесь, а не в блок-обозревателе."
    ),
    "adm.vault.row_title": "{mark} <b>{title}</b>",
    "adm.vault.row_address": "   <code>{address}</code>",
    "adm.vault.accepted_note": "   💰 {amount} {symbol}",
    "adm.vault.native_note": (
        "   ⛽ {amount} {symbol} <i>— монета сети, только на комиссию</i>"
    ),
    "adm.vault.row_empty": "   💰 пусто",
    "adm.vault.footer": (
        "<i>Принимаем USDT (в Solana — USDT и USDC): это и есть оплата. "
        "Монета сети показана отдельно — она нужна только на комиссию "
        "и в оплату не идёт.\n"
        "Балансы читаются у сети при каждом открытии экрана. "
        "Отправлять средства сервис не умеет: ключей от адресов у него нет.</i>"
    ),
    "adm.vault.card_title": "💼 <b>{title}</b>",
    "adm.vault.card_network": "Сеть: {network}",
    "adm.vault.card_address": "Адрес: <code>{address}</code>",
    "adm.vault.card_balance_title": "<b>Сейчас на адресе</b>",
    "adm.vault.card_balance_failed": "Баланс прочитать не удалось.",
    "adm.vault.card_transfers_title": "<b>Переводы за последний час</b>",
    "adm.vault.card_no_transfers": "Ничего не приходило.",
    "adm.vault.card_transfer_line": (
        "   {index}. {amount} {symbol} · блок {block}\n"
        "      от <code>{address}</code>"
    ),
    "adm.vault.ask_address": (
        "➕ <b>Запоминаю адрес в сети {network}</b>\n\n"
        "Пришлите адрес. Он будет проверен тем же кодом, что и кошелёк "
        "мерчанта: адрес, которого не понимает воркер, в памяти бесполезен."
    ),
    "adm.vault.ask_label": (
        "🏷 <b>Как подписать адрес?</b>\n\n"
        "Сеть: {network}\n"
        "Адрес: <code>{address}</code>\n\n"
        "Подпись нужна, чтобы через месяц не разбираться, что это за адрес. "
        "Например: «Приём оплат за пакеты»."
    ),
    "adm.vault.ask_kind": (
        "❓ <b>Чей это адрес?</b>\n\n"
        "Сеть: {network}\n\n"
        "От ответа зависит, можно ли зачислять пришедшее в доход бизнеса: "
        "переводы на адрес мерчанта — не наш доход."
    ),
    "adm.vault.choose_network": "➕ <b>Запомнить адрес</b>\n\nВыберите сеть.",
    "adm.vault.address_rejected": (
        "⚠️ Адрес не принят: {error}\n\n"
        "Пришлите другой адрес или нажмите «Отмена»."
    ),
    "adm.vault.address_not_found": "Адрес не найден",
    "adm.vault.reading_chain": "Читаю цепь…",
    "adm.vault.list_stale": "Список устарел, откройте адрес заново",
    "adm.vault.transfer_gone": "Перевод не найден в списке, откройте адрес заново",
    "adm.vault.not_ours": "Это не наш адрес: зачислять в доход нельзя",
    "adm.vault.remembered": (
        "✅ Адрес запомнен: <b>{title}</b>\n<code>{address}</code>\n\n{note}"
    ),
    "adm.vault.remembered_ours": (
        "Он же стал адресом приёма оплаты за пакеты: в этой сети теперь "
        "можно купить пакет криптой."
    ),
    "adm.vault.remembered_other": "Баланс появится на экране «Наши адреса».",
    "adm.vault.credited": "Зачислено",
    "adm.vault.credited_note": (
        "💳 В доход бизнеса зачислено <b>{amount} {currency}</b>."
    ),
    "adm.vault.forgotten": "Убрано из памяти",
    "adm.vault.forgotten_note": "🗑 Адрес <code>{address}</code> убран из памяти.",
    # --- Админ-пульт: журнал -------------------------------------------
    "adm.journal.empty": (
        "🕓 <b>Журнал действий</b>\n\nПусто: в пульте ещё ничего не делали."
    ),
    "adm.journal.title": "🕓 <b>Журнал действий</b>",
    "adm.journal.line": "• {moment} — {actor}: <b>{action}</b>",
    # --- Админ-пульт: начисление пакета и служебное ---------------------
    "adm.package.choose": (
        "<b>💳 Начислить пакет</b>\n\n"
        "Мерчант: <b>{title}</b>\n"
        "Выберите пакет — сумма возьмётся из тарифа:"
    ),
    "adm.package.not_found": "Пакет не найден",
    "adm.package.credited": "Начислено",
    "adm.package.credited_note": (
        "✅ Начислено: <b>{title}</b> — {price} USDT\nМерчант: <b>{merchant}</b>"
    ),
    "adm.package.movement": "пакет «{title}» ({invoices} инвойсов), вручную",
    # Причина в журнале пульта: строка хранится в записи, поэтому берётся
    # на языке того, кто действие выполнил, а не того, кто потом читает журнал.
    "adm.audit.via_console": "через пульт",
    "error.internal": (
        "⚠️ <b>Внутренняя ошибка</b>\n\n"
        "Действие не выполнено: сбой на нашей стороне, и он записан в журнал. "
        "Попробуйте ещё раз; если повторяется — напишите владельцу сервиса."
    ),
}
