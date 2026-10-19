"""Английский каталог: тот же набор ключей, что в `ru.py`.

ПОЧЕМУ НАБОР КЛЮЧЕЙ ОБЯЗАН СОВПАДАТЬ. Код спрашивает строку по ключу и не
знает, на каком языке его показывают. Пропущенный ключ означал бы «в английском
интерфейсе внезапно русская строка», поэтому совпадение наборов проверяется
тестом, а не глазами.

ПРИМЕРЫ КОДА НЕ ПЕРЕВОДЯТСЯ. В `code.*` и `key.request` лежат куски curl
и Python: их читают как код, и перевод сломал бы копирование. Переведены
только подписи и пояснения к ним.
"""

from __future__ import annotations

MESSAGES: dict[str, str] = {
    # --- Общее ---------------------------------------------------------
    "common.merchant": "merchant",
    "common.invoice_short": "inv.",
    "common.native_coin": "native coin",
    # --- Подписи кнопок ------------------------------------------------
    "btn.stats": "📊 Statistics",
    "btn.payments": "🧾 Payments",
    "btn.new_invoice": "➕ New invoice",
    "btn.wallets": "👛 Wallets",
    "btn.keys": "🔑 API keys",
    "btn.webhook": "🔔 Webhook",
    "btn.unmatched": "⚠️ Unmatched",
    "btn.tariff": "💎 Plan and balance",
    "btn.demo": "🧪 Test payment",
    "btn.help": "❓ Help",
    "btn.admin": "🛠 Console",
    "btn.menu": "🏠 Menu",
    "btn.back_to_menu": "◀️ Menu",
    "btn.cancel": "Cancel",
    "btn.code_sample": "📋 Code sample",
    "btn.check": "✅ Check",
    "btn.i_paid": "✅ I paid — check",
    "btn.find_invoice": "🔍 Find invoice",
    "btn.refresh": "🔄 Refresh",
    "btn.cancel_invoice": "🚫 Cancel invoice",
    "btn.to_payments": "◀️ To payments",
    "btn.confirm_cancel": "🚫 Yes, cancel",
    "btn.keep": "Keep",
    "btn.add_wallet": "➕ Add wallet",
    "btn.disable_wallet": "🗑 Disable {network} · {asset}",
    "btn.wallet_choice": "{network} · {asset}",
    "btn.demo_network": "🧪 {network} · {asset}",
    "btn.asset_choice": "{symbol} ({decimals} decimals)",
    "btn.issue_key": "➕ Issue key",
    "btn.revoke_key": "🗑 Revoke {prefix}…",
    "btn.hook_change_url": "✏️ Change URL",
    "btn.hook_set_url": "✏️ Set URL",
    "btn.hook_rotate": "🔑 Rotate secret",
    "btn.hook_show": "👁 Show secret",
    "btn.hook_clear": "🚫 Disable",
    "btn.hook_resend": "🔁 Retry #{number}",
    "btn.bind_transfer": "🔗 Bind #{number}",
    "btn.crypto": "💳 {title} · {invoices} — crypto",
    "btn.stars": "⭐ {title} · {invoices} — {stars} stars",
    # --- Названия пакетов ----------------------------------------------
    "package.start.title": "Start",
    "package.growth.title": "Growth",
    "package.scale.title": "Scale",
    # --- Состояния счёта -----------------------------------------------
    "status.pending": "awaiting payment",
    "status.partial": "partially paid",
    "status.confirming": "awaiting confirmations",
    "status.paid": "paid",
    "status.expired": "expired",
    "status.cancelled": "cancelled",
    "hint.pending": "waiting for payment — send the client the exact amount with its tail",
    "hint.partial": "part of the amount arrived: the rest will count once the client sends it",
    "hint.confirming": "payment found on chain, waiting for confirmations — do not ship yet",
    "hint.paid": "paid — you can ship the goods",
    "hint.expired": "expired: create a new invoice, this one can no longer be paid by its tail",
    "hint.cancelled": "cancelled by the merchant: it no longer needs to be paid",
    # --- Приветствие и главное меню ------------------------------------
    "welcome.new": (
        "👋 <b>Invora</b> — crypto payments for your Telegram bot.\n\n"
        "We <b>never hold</b> your keys and <b>never take</b> the money: payments "
        "go straight to your own wallet.\n\n"
        "Where to start:\n"
        "1. Add a wallet — where you want to get paid\n"
        "2. Issue an API key — your bot uses it to create invoices\n"
        "3. Set the webhook URL — where notifications are sent\n"
        "4. Run a test payment\n\n"
        "Pick a section:"
    ),
    "welcome.back": "Welcome back, {title}!\n\nPick a section:",
    "main.title": "<b>Invora</b> — control panel\n",
    "main.invoices_total": "Invoices in total: <b>{count}</b>",
    "main.paid": "Paid: <b>{count}</b>",
    "main.pending": "Awaiting payment: <b>{count}</b>",
    "main.wallets": "Wallets: <b>{count}</b>",
    "main.keys": "Active keys: <b>{count}</b>",
    "main.webhook_on": "Webhook: <b>configured</b>",
    "main.webhook_off": "Webhook: <i>not configured</i>",
    "main.stars": "⭐ Stars received: <b>{count}</b>",
    "main.unmatched": "\n⚠️ Unmatched payments: <b>{count}</b>",
    "main.start_hint": "\nStart by adding a wallet.",
    # --- Помощь --------------------------------------------------------
    "help.title": "<b>How it works</b>\n",
    "help.intro": (
        "Invora is a non-custodial gateway. Private keys stay with you, and "
        "the money arrives directly at your address. We can neither freeze "
        "nor refund a payment — and we take no cut of your turnover.\n"
    ),
    "help.order_title": "<b>Setup order</b>",
    "help.step1": (
        "1. <b>Wallet.</b> Paste the address — for Tron both base58 (T…) "
        "and hex (41…) work."
    ),
    "help.step2": "2. <b>API key.</b> Shown once. Keep it like a password.",
    "help.step3": (
        "3. <b>Webhook.</b> Set an HTTPS URL. The signature arrives in the "
        "<code>X-Invora-Signature</code> header as <code>t=…,v1=…</code>: it is "
        "HMAC-SHA256 over <code>t + \".\" + request_body</code>."
    ),
    "help.step4": (
        "4. <b>Creating an invoice.</b> <code>POST /v1/invoices</code> with the "
        "<code>Authorization: Bearer &lt;key&gt;</code> header."
    ),
    "help.amount_title": "\n<b>The amount matters</b>",
    "help.amount_body": (
        "The response contains an amount with a unique tail (for example "
        "<code>10.004271</code>). The payer must send <b>exactly that</b> — the "
        "tail is how the payment is matched to the invoice. If the amount is "
        "rounded, the payment lands in “Unmatched”, where you can bind it by hand."
    ),
    "help.events_title": "\n<b>Webhook events</b>",
    "help.event_confirmed": "<code>payment.confirmed</code> — you can ship the goods",
    "help.event_reverted": (
        "<code>payment.reverted</code> — the payment left the chain (reorg), take the goods back"
    ),
    "help.event_expired": "<code>invoice.expired</code> — the invoice timed out",
    "help.note": (
        "\n<i>An address can be written in several formats — that is the main "
        "cause of “lost” payments. That is why the address is checked when added.</i>"
    ),
    "help.docs": "\nAPI documentation: <code>GET /docs</code> on your domain.",
    # --- Кошельки ------------------------------------------------------
    "wallets.empty": (
        "👛 <b>Wallets</b>\n\nNone yet. Add the address you want to get paid to."
    ),
    "wallets.title": "👛 <b>Wallets</b>\n",
    "wallets.item": "{index}. <b>{network} · {asset}</b>\n   <code>{address}</code>",
    "wallets.original_form": "   <i>as entered: {address}</i>",
    "wallets.attribution": "   attribution: {mode}",
    "wallets.mode_amount": "unique amount",
    "wallets.mode_hd": "HD addresses",
    "wallets.footer": (
        "\n<i>A wallet with active invoices cannot be disabled — wait for them to close.</i>"
    ),
    "wallet.added_title": "✅ Wallet added\n",
    "wallet.field_network": "Network: <b>{network}</b>",
    "wallet.field_asset": "Asset: <b>{asset}</b>",
    "wallet.field_address": "Address: <code>{address}</code>",
    "wallet.canonical_note": (
        "\n<i>The address is stored in canonical form. What you sent: "
        "<code>{address}</code></i>"
    ),
    "wallet.next_step": "\nNow issue an API key so your bot can create invoices.",
    "wallet.ask_address": "Send the wallet address you want to receive payments at.",
    "wallet.hint_tron": (
        "For Tron either of the two formats works — <code>T…</code> "
        "(base58) or <code>41…</code> (hex). The address is stored in "
        "canonical form so payments are never lost."
    ),
    "wallet.hint_bsc": (
        "For BSC send an address like <code>0x…</code> — 40 hex characters. "
        "Case does not matter: the address is stored in lower case so payments "
        "are never lost."
    ),
    "wallet.hint_ton": (
        "For TON either form works — raw (<code>0:…</code>) or friendly "
        "(<code>EQ…</code>, <code>UQ…</code>). The address is brought to "
        "canonical form so payments are never lost."
    ),
    "wallet.hint_solana": (
        "For Solana send a base58 address — 32–44 characters. The address is "
        "checked before saving so payments are never lost."
    ),
    "wallet.choose_network": "Choose a network:",
    "wallet.choose_asset": "Network <b>{network}</b>. Choose an asset:",
    "wallet.network_unsupported": "Network {network} is not supported yet",
    "wallet.retry_address": "\n\nSend another address or press “Cancel”.",
    "wallet.disabled": "Wallet disabled",
    # --- API-ключи -----------------------------------------------------
    "keys.empty": (
        "🔑 <b>API keys</b>\n\nNone yet. Your bot needs a key to create "
        "invoices through the API."
    ),
    "keys.title": "🔑 <b>API keys</b>\n",
    "keys.item": (
        "{index}. <code>{prefix}…</code> — <b>{state}</b>\n"
        "   created: {created}, last used: {used}"
    ),
    "keys.state_revoked": "revoked",
    "key.source_bot": "issued in the bot",
    "key.issued_alert": "Key issued",
    "key.revoked": "Key revoked",
    "keys.state_active": "active",
    "keys.used_never": "never used",
    "keys.label": "   label: {label}",
    "keys.footer": (
        "\n<i>The full key is shown only once — when it is issued. Only its hash "
        "is stored, so it cannot be recovered.</i>"
    ),
    "key.issued_title": "🔑 <b>API key issued</b>\n\n",
    "key.copy_now": (
        "⚠️ <b>Copy it now.</b> This is the only time the key is visible: "
        "only its hash is stored, so it cannot be recovered.\n\n"
        "API request:"
    ),
    "key.request": (
        "<code>curl -X POST https://&lt;your-domain&gt;/v1/invoices \\\n"
        "  -H \"Authorization: Bearer {key}\" \\\n"
        "  -H \"Content-Type: application/json\" \\\n"
        "  -d '{{\"amount\":\"10.50\"}}'</code>"
    ),
    # --- Вебхук --------------------------------------------------------
    "webhook.title": "🔔 <b>Webhook</b>\n",
    "webhook.url": "URL: <code>{url}</code>",
    "webhook.url_missing": "URL: <i>not set — payment notifications are not delivered</i>",
    "webhook.secret": "\nSecret for signature checks:\n<code>{secret}</code>",
    "webhook.secret_set": "\nSecret: <b>set</b> (press “Show secret” to see it)",
    "webhook.secret_missing": "\nSecret: <i>not created</i>",
    "webhook.secret_broken": (
        "\n⚠️ <b>The secret cannot be read</b>: the encryption key has changed.\n"
        "Until the secret is rotated, events are <b>not delivered</b> — there is "
        "nothing to sign them with. Press “🔑 Rotate secret”."
    ),
    "webhook.check": (
        "\nSignature check:\n"
        "<code>HMAC-SHA256(secret, f\"{{t}}.{{body}}\")</code>,\n"
        "header <code>X-Invora-Signature: t=…,v1=…</code>"
    ),
    "webhook.failed": (
        "\n⚠️ Not delivered after all attempts: <b>{failed}</b>\n"
        "<i>Press “Retry” to send the event again.</i>"
    ),
    "webhook.delivered": "\n✅ Events delivered: <b>{delivered}</b>",
    "hook.prompt": (
        "Send the <b>HTTPS</b> address events should be sent to.\n\n"
        "Example: <code>https://bot.example.com/invora/webhook</code>\n\n"
        "The address is checked before saving: HTTP will not do (events carry\n"
        "amounts and invoice numbers), and neither will an address on a private\n"
        "network."
    ),
    "hook.retry": "\n\nSend another URL or press “Cancel”.",
    "hook.rotated": "The secret is rotated — update it in your bot",
    "hook.secret_broken_alert": (
        "The secret cannot be read: the encryption key changed. "
        "Press “🔑 Rotate secret” — the old one cannot be restored."
    ),
    "hook.secret_missing_alert": "No secret yet — set the webhook URL first",
    "hook.disabled": "Notification delivery is disabled",
    "hook.requeued": "The delivery is queued again",
    "alert.bad_delivery": "Invalid delivery number",
    # --- Статистика ----------------------------------------------------
    "stats.title": "📊 <b>Statistics</b>\n",
    "stats.total": "Invoices in total: <b>{count}</b>",
    "stats.by_status": "  · {label}: {count}",
    "stats.paid_7d": "\nPaid in the last 7 days: <b>{count}</b>",
    "stats.volumes_title": "\n<b>Received by asset</b>",
    "stats.volume_line": "  · {network} {asset}: <b>{amount}</b> ({invoices} {short})",
    "stats.no_payments": "\n<i>No confirmed payments yet.</i>",
    "stats.stars_title": "\n<b>Telegram Stars</b>",
    "stats.stars_received": "  · received: <b>{stars}</b> ⭐ ({payments} payments)",
    "stats.stars_refunded": "  · refunded: {stars} ⭐",
    "stats.wallets": "\nWallets active: {count}",
    "stats.keys": "Keys active: {count}",
    "stats.unmatched": "Unmatched: {count}",
    # --- Несопоставленные ----------------------------------------------
    "unmatched.empty": (
        "✅ <b>Unmatched payments</b>\n\nEmpty. Every incoming transfer is "
        "matched to an invoice."
    ),
    "unmatched.title": "⚠️ <b>Unmatched payments</b>\n",
    "unmatched.intro": (
        "These transfers arrived at your addresses, but the amount matched no "
        "active invoice — usually because the payer rounded it. The money is "
        "already yours: bind the payment to an invoice by hand, or leave it as is.\n"
    ),
    "unmatched.item": (
        "{header} — {amount} {asset}\n"
        "   from <code>{from_address}</code>\n"
        "   tx <code>{tx}</code>, block {block}"
    ),
    "unmatched.native": (
        "{header} — {amount} {asset} ⚠️\n"
        "   <b>This is the network coin, not a token.</b> It does not count as "
        "payment and the invoice stays open. The transfer cannot be returned: "
        "the service holds no keys to the address.\n"
        "   from <code>{from_address}</code>\n"
        "   tx <code>{tx}</code>, block {block}"
    ),
    "unmatched.comment": "   💬 <i>{comment}</i>",
    "bound.title": "✅ Transfer bound\n\n",
    "bound.line": "Transfer <b>#{number}</b> → invoice <code>{invoice}</code>\n",
    "bound.received": "Received: <b>{received}</b> of {amount} {asset}\n",
    "bound.result": "Result: {result}",
    "bound.kind_paid": "invoice closed",
    "bound.kind_overpaid": "invoice closed with an overpayment",
    "bound.kind_partial": "partial payment credited",
    "bound.kind_none": "amount not credited",
    # --- Платежи -------------------------------------------------------
    "payments.empty_recent": "💸 <b>Payments</b>\n\nNo confirmed payments yet.",
    "payments.recent_title": "💸 <b>Latest payments</b>\n",
    "payments.recent_item": (
        "· {amount} {asset} — <code>{invoice}</code>\n  tx <code>{tx}</code>"
    ),
    "payments.empty": (
        "💸 <b>Payments</b>\n\nNo payments yet.\n\n"
        "<i>As soon as a client pays an invoice, the payment appears here and "
        "your bot receives a webhook event.</i>"
    ),
    "payments.title": "💸 <b>Payments</b> — {total} in total, page {page} of {pages}",
    "payments.item": (
        "{mark} <b>{amount} {asset}</b>{stamp}\n"
        "  invoice <code>{invoice}</code>, tx <code>{tx}</code>"
    ),
    "payments.reorg_warning": (
        "⚠️ <i>The transfer left the chain (reorg). Goods for this payment "
        "must be taken back.</i>"
    ),
    "payments.invoice_line": "<code>{invoice}</code> — {amount} {asset} ({status})",
    # --- Карточка счёта ------------------------------------------------
    "card.title": "🧾 <b>Invoice {number}</b>",
    "card.status": "State: <b>{status}</b> — {hint}",
    "card.amount": "To pay: <b>{amount} {asset}</b> ({network})",
    "card.received": "Received: <b>{received}</b>",
    "card.overpaid": ", overpaid {amount}",
    "card.address": "Address: <code>{address}</code>",
    "card.time_left": "Time left: <b>{minutes} min</b>",
    "card.expired": "Expired — refresh the state.",
    "card.transfer_found": (
        "Transfer found: <b>{confirmations}</b> of {required} confirmations"
    ),
    "card.confirmations": "Confirmations: <b>{confirmations}</b> of {required}",
    "card.paid_at": "Paid: {stamp}",
    "card.transfers_title": "<b>Transfers</b>",
    "card.transfer_line": (
        "· {amount} {asset} — <code>{tx}</code>, {confirmations} confirmations"
    ),
    "card.no_transfers": "<i>No transfers for this invoice yet.</i>",
    "cancel.title": "🚫 <b>Cancel invoice {number}?</b>\n\n",
    "cancel.amount": "To pay: <b>{amount} {asset}</b> ({network})\n\n",
    "cancel.consequences": (
        "What happens: the invoice stops awaiting payment and the reserved "
        "amount returns to circulation — a new invoice may get the same tail.\n"
        "If the client has already sent the transfer, do not cancel: a payment "
        "to a cancelled invoice is not credited and lands in “Unmatched”."
    ),
    # --- Счёт из меню --------------------------------------------------
    "new_invoice.title": "➕ <b>New invoice</b>\n\n",
    "new_invoice.fields": "Network: <b>{network}</b>, asset: <b>{asset}</b>\n",
    "new_invoice.left": "Manual invoices left: <b>{left}</b>\n\n",
    "new_invoice.ask": "Send the amount — for example <code>1.5</code>.\n\n",
    "new_invoice.note": (
        "<i>This is a real invoice: it counts in your statistics and in the free "
        "limit. Next you get the usual invoice card — the same one your clients’ "
        "payments have, with refresh and cancel.</i>"
    ),
    "new_invoice.no_wallets": (
        "➕ <b>New invoice</b>\n\n"
        "An invoice is issued to your wallet — the address you accept payments "
        "at. Add a wallet and come back here."
    ),
    "new_invoice.choose_network": "➕ <b>New invoice</b>\n\nWhich network?",
    "manual.exhausted": (
        "➕ <b>New invoice</b>\n\n"
        "No manual invoices left: all <b>{limit}</b> are used.\n\n"
        "This is a limit of the tool, not of the plan: invoices created through "
        "the API are not limited and work as usual. If you need more manual "
        "invoices — write to the service owner, the limit is raised by a setting."
    ),
    "manual.exhausted_short": "All manual invoices are used",
    "stars.rejected": (
        "⚠️ <b>Telegram rejected the Stars invoice</b>\n\n"
        "Reason from Telegram: <code>{reason}</code>\n\n"
        "Telegram issues the Stars invoice itself, so a refusal is about the "
        "bot's configuration, not about our service. What to check: payments must "
        "be enabled for the bot in @BotFather (<b>Bot Settings → Payments</b>).\n\n"
        "<i>Crypto payments do not depend on this — they always work.</i>"
    ),
    # --- Тариф и пакеты ------------------------------------------------
    "topup.ask_network": (
        "💳 <b>Buying the “{title}” package</b>\n\n"
        "{price} {currency} · {invoices} invoices\n\n"
        "Which network should the invoice use? Pay in the same network: "
        "a transfer from another one will not be credited to this invoice."
    ),
    "tariff.title": "💎 <b>Plan and balance</b>",
    "tariff.plan": "Plan: <b>{plan}</b>",
    "tariff.free": "Free invoices this month: <b>{left}</b> of {limit}",
    "tariff.price_after": "After that every invoice costs <b>{price} {currency}</b>",
    "tariff.balance": "Balance: <b>{balance} {currency}</b>",
    "tariff.blocked": "⛔️ <b>Invoices cannot be created: {reason}</b>",
    "tariff.refill": "Top up the balance to continue.",
    "tariff.grace": (
        "⚠️ The free invoices are over and the balance is empty. The service "
        "keeps working until <b>{until}</b>, after that invoices stop being created."
    ),
    "tariff.beyond_free": "Invoices beyond the free limit: <b>{count}</b>",
    "tariff.movements_title": "<b>Balance movements</b>",
    "tariff.movement_line": "· {sign}{amount} {currency} — {description}",
    "tariff.packages_title": "<b>Invoice packages</b>",
    "tariff.package_line": (
        "· <b>{title}</b> — {invoices} invoices for <b>{price} {currency}</b>{stars}"
    ),
    "tariff.per_invoice": "   that is {price} {currency} per invoice",
    "tariff.footer": "<i>A purchased package is credited to the balance right after payment.</i>",
    "tariff.stars_suffix": ", {stars} ⭐",
    "topup.invoice": (
        "🧾 <b>Buying the “{title}” package</b>\n\n"
        "Amount: <b>{amount} {asset}</b>\n"
        "Network: <b>{network}</b>\n"
        "Invoice: <code>{invoice}</code>\n\n"
        "Send <b>exactly this amount</b> — the tail is how the payment finds "
        "your invoice. If it is rounded, the money arrives but is credited by hand.\n\n"
        "<i>Package: {invoices} invoices for {price} {currency}.</i>"
    ),
    "topup.address": "Address: <code>{address}</code>",
    "link.fallback": (
        "\n\n⚠️ <b>If the wallet button did not open</b> — no problem: "
        "the address and amount are in this message above, copy them manually. "
        "The payment is matched by the amount."
    ),
    "landing.beta": (
        "The first merchants to connect get the Start package free: "
        "500 invoices. We ask one thing in return: tell us what is broken."
    ),
    "landing.pkg_size": "{invoices} invoices",
    "landing.pkg_per_invoice": "{price} USDT per invoice",
    "landing.pkg_stars": "or {stars} ⭐",
    "landing.net_enabled": "enabled",
    "landing.net_disabled": "disabled",
    "landing.net_live": "verified with live payments",
    "landing.net_ready": "code ready, no live payments yet",
    "landing.net_stars_off": "not processed",
    "landing.net_stars_note": "your bot accepts the stars, we account for them",
    "btn.wallet_open": "💳 Open in {wallet}",
    "btn.wallet_redirect": "🔗 {wallet} — follow the link",
    "btn.support": "🆘 Support",
    "btn.write_owner": "✉️ Message the owner",
    "btn.write_merchant": "✉️ Message the merchant",
    # --- Поддержка -------------------------------------------------------
    "support.ask": (
        "🆘 <b>Support</b>\n\n"
        "Write a message — it goes to the service owner, and the answer "
        "comes back here.\n\n"
        "<i>Describe what you sent and what you got in response: that makes "
        "sorting it out faster.</i>"
    ),
    "support.owner": (
        "🆘 <b>Merchant request</b>\n\n"
        "From: {title} (id {identifier})\n\n{text}\n\n"
        "<i>Reply to this message — the answer goes to the merchant.</i>"
    ),
    "support.sent": "✅ <b>The request is sent</b>\n\nThe answer will come to this chat.",
    "support.unavailable": (
        "⚠️ <b>Support is unavailable</b>\n\n"
        "No recipient for requests is configured, so the message was not sent. "
        "Contact the service owner another way."
    ),
    "support.reply_delivered": "💬 <b>Answer from support</b>\n\n{text}",
    "support.reply_sent": "✅ The answer is sent to the merchant.",
    "support.reply_unknown": (
        "I cannot tell whom to answer: this is not a reply to a request. "
        "Reply to the request message and I will deliver the answer."
    ),
    "support.reply_failed": (
        "⚠️ The answer was not delivered: the merchant may have blocked the bot."
    ),
    "owner.message": "✉️ <b>Message from the service owner</b>\n\n{text}",
    "owner.message_hint": (
        "\n\n<i>You can reply through “Support”: the message reaches a person.</i>"
    ),
    "package.granted": (
        "✅ <b>The “{title}” package is credited</b>\n\n"
        "Invoices in the package: <b>{invoices}</b>\n"
        "Balance: <b>{balance} {currency}</b>\n\n"
        "Charges are automatic once the free invoices run out."
    ),
    # --- Тестовый платёж -----------------------------------------------
    "demo.invoice": (
        "🧪 <b>Test payment</b>\n\n"
        "{network_line}"
        "Let us walk the whole path: you send a minimal amount to yourself, and "
        "the service finds it, confirms it and shows it.\n\n"
        "Send exactly <b>{amount} {asset}</b>\nto the address\n"
        "<code>{address}</code>\n\n"
        "Invoice: <code>{invoice}</code>, valid for 30 minutes.\n\n"
        "<i>The amount tail is required: it is what links the payment to this "
        "invoice. Round it and the payment lands in unmatched.</i>\n\n"
        "Press “Check” after sending."
    ),
    "demo.network_line": "Network: <b>{network}</b>\n\n",
    "demo.success": (
        "✅ <b>The payment went all the way</b>\n\n"
        "Invoice <code>{invoice}</code> is paid, confirmations are collected, "
        "and the webhook event is queued.\n\n"
        "So it works: the wallet accepts, the indexer sees it, matching finds "
        "it, confirmations are counted.\n\n"
        "Next step is to call it from your bot. A ready example: “Help” → "
        "“Code sample”."
    ),
    # --- Пример кода ---------------------------------------------------
    "code.title": "📋 <b>Code sample</b>\n\n",
    "code.curl_title": "<b>1. From the terminal (check in a minute)</b>\n",
    "code.curl": (
        "<pre>curl -X POST {api}/v1/invoices \\\n"
        "  -H \"Authorization: Bearer YOUR_KEY\" \\\n"
        "  -H \"Content-Type: application/json\" \\\n"
        "  -d '{{\"amount\": \"10.00\", \"asset\": \"USDT\",\n"
        "       \"network\": \"tron\", \"ttl_seconds\": 1800}}'</pre>\n"
    ),
    "code.curl_note": (
        "The response carries <code>amount</code> with its tail and the address. "
        "Show that amount to the buyer — they must send exactly it.\n\n"
    ),
    "code.aiogram_title": "<b>2. In an aiogram bot</b>\n",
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
    "code.webhook_title": "<b>3. The webhook event</b>\n",
    "code.webhook_note": (
        "Once the payment is confirmed you get <code>payment.confirmed</code> "
        "with the <code>X-Invora-Signature</code> header. Verify the signature "
        "and ship the goods only on this event."
    ),
    # --- Короткие ответы на нажатия ------------------------------------
    "alert.unavailable": "Not available",
    "alert.not_cancellable": "This invoice cannot be cancelled",
    "alert.wallet_not_found": "Wallet not found",
    "alert.wallet_needed": "Add a wallet first",
    "alert.invoice_not_found": "Invoice not found",
    "alert.stars_not_configured": "Stars payments are not configured",
    "alert.stars_package_absent": "This package is not sold for Stars",
    "alert.unknown_package": "This package is no longer sold",
    "alert.cancelled": "Cancelled",
    "alert.session_expired": "The session expired, open the section again.",
    "alert.session_expired_start": "The session expired, start again.",
    "alert.bad_choice": "Invalid choice",
    "alert.package_gone": "This package no longer exists",
    "alert.crypto_not_configured": (
        "Crypto payments are not configured: add our receiving address in the console"
    ),
    "alert.bad_action": "Invalid action",
    "alert.network_not_configured": "No receiving address in this network",
    "alert.bad_transfer": "Invalid transfer number",
    "tariff.credited": "Credited",
    "amount.hint": (
        "Send the amount as a number, for example <code>1.5</code>.\n\n"
        "The only limit is the number of decimals the asset has (USDT has six)."
    ),
    "pay.cancel_too_late": (
        "Only an invoice that is still awaiting payment can be cancelled: "
        "refresh the card"
    ),
    "pay.cancelled": "Invoice cancelled",
    "pay.find_prompt": (
        "🔍 <b>Find an invoice</b>\n\n"
        "Send the invoice number — the one the buyer sees."
    ),
    "pay.find_retry": "\n\nSend another number or press “Cancel”.",
    "demo.need_wallet": (
        "🧪 <b>Test payment</b>\n\n"
        "A wallet is needed for the check: you will pay yourself, to your own "
        "address. Add a wallet and come back here."
    ),
    "demo.choose_network": (
        "🧪 <b>Test payment</b>\n\n"
        "Which network should be checked? You will send the payment to yourself, "
        "to your address in the chosen network."
    ),
    "demo.paid": "Paid",
    "demo.not_paid": "Not paid yet",
    "stars.not_credited": (
        "⚠️ <b>Payment not credited</b>\n\n{reason}\n\n"
        "Write to the service owner: the payment is identified by number "
        "<code>{charge}</code>"
    ),
    "stars.invoice_title": "“{title}” package",
    "stars.invoice_description": "{invoices} Invora invoices for {price} {currency}",
    "stars.problem_title": "invoice title: {length} characters, at most {limit}",
    "stars.problem_description": "invoice description: {length} characters, at most {limit}",
    "stars.problem_payload": "invoice payload: {length} bytes, at most {limit}",
    "stars.problem_no_stars": "the package has no Stars price",
    "stars.invalid_alert": "Invoice not created: {problem}",
    "stars.rejected_alert": "Telegram rejected the invoice: {reason}",
    "unm.prompt": (
        "Send the <b>invoice ID</b> this transfer should be bound to.\n\n"
        "The ID is the <code>public_id</code> value from the API response when "
        "the invoice was created."
    ),
    "unm.card": "Transfer <b>#{number}</b>.\n\n{prompt}",
    "unm.retry": "\n\nSend another invoice ID or press “Cancel”.",
    "alert.suspended": "⛔️ Access to the service is suspended.",
    "alert.suspended_hint": (
        "Invoices and the panel are closed until the owner lifts the pause. "
        "The data is kept and the pause is lifted where it was set.\n\n"
        "If this is unexpected or you need to clarify the reason, write to us: "
        "the message reaches a person rather than the void."
    ),
    "alert.pending": (
        "🕓 <b>Your request is under review</b>\n\n"
        "Access is opened by a person: we look at the bot and where the payments "
        "will come from. That keeps criminal flows out before the first payment "
        "rather than after it.\n\n"
        "<i>Usually this takes less than a day on business days.</i>"
    ),
    # --- Заявка на проверку (мерчант) -----------------------------------
    "app.title": "🧾 <b>Request for review</b>",
    "app.intro": (
        "🧾 <b>Request for review</b>\n\n"
        "So that we can open access, tell us about the service: what you sell, "
        "a link to the bot or site, and how the flow works. That is three "
        "short answers."
    ),
    "app.empty": "not filled in",
    "app.line.what": "What you sell: {value}",
    "app.line.link": "Link: {value}",
    "app.line.flow": "How the flow works: {value}",
    "app.submitted_at": "Submitted: {moment}",
    "app.hint": "We review by hand: usually less than a day on business days.",
    "app.ask.what": (
        "What do you sell? One or two phrases: “access to a private channel”, "
        "“a VPN subscription”, “in-game currency”."
    ),
    "app.ask.link": "Send a link: https://… or @botname.",
    "app.ask.flow": "Describe the flow: what the buyer gets, how and when after payment.",
    "app.btn.fill": "📝 Fill in the request",
    "app.btn.show": "🧾 My request",
    "app.btn.fix": "✏️ Fix and send again",
    "app.btn.edit_what": "✏️ What I sell",
    "app.btn.edit_link": "✏️ The link",
    "app.btn.edit_flow": "✏️ The flow",
    "app.btn.submit": "✅ Send the request",
    "app.btn.resubmit": "✅ Send again",
    "app.btn.back": "↩️ Back to the request",
    "app.sent": (
        "✅ <b>The request is sent</b>\n\n"
        "The service owner will review it and answer in this chat. "
        "Usually less than a day on business days."
    ),
    "app.sent_short": "Sent",
    "app.unchanged": "Nothing has changed — there is no need to send it again.",
    "app.closed": "The request is no longer filled in: access is already open or closed by the owner.",
    "app.rejected_title": "⛔️ <b>The request was rejected</b>",
    "app.rejected_reason": "Reason: {reason}",
    "app.rejected_no_reason": "The reason was not given.",
    "app.rejected_hint": "Fix the request and send it again — that is allowed.",
    "alert.suspended_short": "Access suspended",
    "alert.wallet_gone": "The wallet is no longer available — start again.",
    "alert.internal_error": "Internal error, please try again",
    "error.prefix": "⚠️ {message}",
    # --- Отказы сервисов -----------------------------------------------
    "err.wallet.not_found": "wallet not found",
    "err.wallet.exists": "this wallet is already added",
    "err.wallet.limit": "the limit of active wallets for {asset} is reached: {limit}",
    "err.wallet.invoices_open": (
        "the wallet has {count} active invoices: wait for them to close"
    ),
    "err.wallet.hd_unsupported": (
        "HD mode is not implemented yet: send a plain address, "
        "attribution will use the unique amount"
    ),
    "err.wallet.asset_unverified": (
        "the asset {asset} has not been verified yet and cannot be used"
    ),
    "err.address.rejected": "the address was rejected: {reason}",
    "err.key.not_found": "key not found",
    "err.key.revoked": "the key is already revoked",
    "err.key.limit": (
        "the limit of active keys ({limit}) is reached: revoke the ones you do not need"
    ),
    "err.hook.rejected": "the webhook URL was rejected: {reason}",
    "err.transfer.not_found": "transfer not found",
    "err.transfer.bound": "this transfer is already bound",
    "err.transfer.wallet_missing": "the wallet of the transfer was not found",
    "err.transfer.network_mismatch": (
        "the transfer and the invoice belong to different networks or assets: "
        "{transfer} versus {invoice}"
    ),
    "err.invoice.not_found": "invoice not found",
    "err.invoice.not_cancellable": (
        "an invoice in the state {status} cannot be cancelled: "
        "it already has a payment or it is closed"
    ),
    "err.invoice.partial_cancel": (
        "part of the amount has already been received on the invoice: "
        "cancelling would lose the link to the payment, look into it by hand"
    ),
    "err.invoice.not_found_by_number": "no invoice with that number was found",
    "err.invoice.not_found_for_merchant": (
        "invoice {number} was not found for this merchant"
    ),
    "err.billing.blocked": (
        "an invoice cannot be created: {reason}. Top up the balance — "
        "section “Plan and balance”."
    ),
    "err.billing.not_stars": "the payment is in {currency}, not in Stars: cannot credit",
    "err.billing.amount_mismatch": (
        "{paid} stars were paid instead of {expected}: the package is not "
        "credited, look into the payment"
    ),
    "err.billing.crypto_not_configured": (
        "crypto payment in {network} is not configured: the service owner must "
        "add our receiving address in the console (section “Our addresses”)"
    ),
    "err.billing.not_confirmed": "the payment is not confirmed yet",
    "err.billing.received_mismatch": (
        "{received} was received instead of {expected}: the package is not "
        "credited, the payment needs a review"
    ),
    "err.billing.already_granted": "the package for this payment is already credited",
    # --- Заявка: отказы, которые видит человек ---------------------------
    "err.application.empty_what": (
        "Write what you sell: without it the request cannot be reviewed."
    ),
    "err.application.empty_link": "A link is needed: https://… or @botname.",
    "err.application.empty_flow": (
        "Describe the flow: what the buyer gets, how and when after payment."
    ),
    "err.application.long_what": "Too long: up to {limit} characters.",
    "err.application.long_flow": "Too long: up to {limit} characters.",
    "err.application.bad_link": (
        "The link was not recognised. Send https://… or @botname."
    ),
    "err.application.too_soon": (
        "A request can be sent once a day. The next one is possible after {moment}."
    ),
    # --- Записи, которые сохраняются и показываются потом ------------------
    "billing.reason.suspended": "the account is suspended",
    "billing.reason.free_used": "the free invoices are used up",
    "billing.reason.balance_expired": (
        "the balance is used up and the top-up period has ended"
    ),
    "ledger.charge": "invoice {invoice}",
    "ledger.package": "“{title}” package ({invoices} invoices): {note}",
    "ledger.stars": "{reference} “{title}” package",
    "ledger.topup": "payment for invoice {invoice}",
    "ledger.transfer": "{network}: transfer {reference}",
    "adm.audit.was": "was: {status}",
    "adm.audit.credited": "credited {amount}, {note}",
    "adm.audit.bound": "to invoice {invoice} ({kind})",
    "adm.audit.requeued": "{event} for merchant {merchant}",
    "adm.audit.approved": "the moderation request was approved",
    "adm.audit.rejected": "the request was rejected: {reason}",
    "adm.audit.application_first": "the request was sent by the merchant",
    "adm.audit.application_updated": "the request was updated by the merchant",
    "adm.audit.messaged": "messaged the merchant by hand",
    "adm.vault.adapters_failed": "the networks could not be built: {reason}",
    # --- Ошибки доставки вебхука ------------------------------------------
    "hook.error.url": "the URL was rejected: {reason}",
    "hook.error.rejected": "the receiver answered {status}, no retry is needed",
    "hook.error.status": "the receiver answered {status}",
    "hook.error.network": "network error: {kind}: {reason}",
    "hook.error.attempts": "the delivery attempts are exhausted",
    "hook.error.merchant_missing": "merchant not found",
    "hook.error.no_url": "the merchant has no webhook_url set",
    "hook.error.no_secret": "the merchant has no webhook secret",
    "hook.error.secret": "the secret was not decrypted: {reason}",
    "err.delivery.not_found": "delivery not found",
    "err.delivery.not_failed": (
        "only a failed delivery can be retried, the current status is {status}"
    ),
    "err.delivery.merchant_missing": "the merchant of the delivery was not found",
    "err.asset.unknown": (
        "the asset {network}:{symbol} is not registered. Known ones: {known}"
    ),
    "err.network.unsupported": "network {network} is not supported. Available: {known}",
    "err.network.unsupported_short": "network {network} is not supported",
    "err.topic.length": "topic must be 32 bytes, {length} received",
    "err.topic.not_hex": "topic is not hex: {topic}",
    "err.vault.address_not_found": "address not found",
    "err.vault.address_exists": "the address is already added",
    "err.vault.address_unparsed": "the address was not parsed: {reason}",
    "err.vault.transfer_credited": "this transfer is already credited",
    # --- Проверка URL вебхука ---------------------------------------------
    "err.url.length": "the URL is empty or longer than {limit} characters",
    "err.url.scheme": "only {expected} is allowed, {actual} received",
    "err.url.no_scheme": "no scheme",
    "err.url.no_host": "the URL has no host name",
    "err.url.credentials": "credentials in a webhook URL are not allowed",
    "err.url.service_host": "a service host is not allowed: {host}",
    "err.url.forbidden_target": "the destination address is not allowed: {host}",
    "err.url.resolve_failed": "could not resolve the name {host}: {reason}",
    "err.url.no_address": "the name {host} does not resolve to any address",
    "err.url.forbidden_addresses": (
        "the host {host} points to forbidden addresses: {addresses}"
    ),
    # --- Проверка адреса -------------------------------------------------
    "err.address.empty": "empty address",
    "err.address.empty_solana": "empty Solana address",
    "err.address.evm_length": (
        "an EVM address must contain {expected} hex characters, {length} received"
    ),
    "err.address.not_hex": "not a hex address: {address}",
    "err.address.solana_char": "the character {char} is not from base58",
    "err.address.solana_length": (
        "a Solana address must be 32 bytes, {length} received: {address}"
    ),
    "err.address.tron_char": "invalid base58 character: {char}",
    "err.address.tron_short": "base58check is too short: {value}",
    "err.address.tron_checksum": "the address checksum is invalid: {value}",
    "err.address.tron_format": "this does not look like a Tron address: {address}",
    "err.address.tron_prefix": (
        "a Tron hex address must start with 41, {prefix} received"
    ),
    "err.address.tron_unknown": "unrecognised Tron address format: {address}",
    "err.address.ton_not_raw": "not a raw TON address: {address}",
    "err.address.ton_workchain": "workchain is out of range: {workchain}",
    "err.address.ton_friendly_length": (
        "a TON friendly address is {expected} characters long, {length} received"
    ),
    "err.address.ton_not_base64": "the address is not base64url: {address}",
    "err.address.ton_payload": (
        "a friendly address must be 36 bytes, {length} received"
    ),
    "err.address.ton_checksum": (
        "the address checksum is invalid (expected {expected}, got {actual}): "
        "a typo is likely"
    ),
    # --- Сообщения воркеров мерчанту -----------------------------------
    "notify.webhook_failed": (
        "⚠️ <b>The payment notification was not delivered</b>\n\n"
        "Event: <code>{event}</code>\n"
        "URL: <code>{url}</code>\n"
        "Attempts: {attempts}\n"
        "Last error: {error}\n\n"
        "Check that your webhook is reachable and answers 200. While delivery "
        "is broken your bot will not learn about new payments — the statuses "
        "are always available through the API."
    ),
    "notify.error_unknown": "unknown",
    # --- Тревоги владельцу сервиса ---------------------------------------
    "alert.owner.cursor_jump": (
        "{network}: reading the chain fell behind, the cursor was pulled up to "
        "the head. {skipped} units were skipped (cursor {from_block} → "
        "{to_block}). Check the incoming payments on unpaid invoices by hand — "
        "a payment could have landed in the skipped window"
    ),
    "alert.owner.lag": (
        "{network}: reading the chain does not catch up with the head. "
        "The lag is {lag} units (cursor {cursor}, head {head}). Payments are "
        "found with a delay"
    ),
    "alert.owner.reorg": (
        "{network}: block reorg at height {height}. Invoice #{invoice} "
        "(“{merchant}”) was reverted, the merchant received the "
        "payment.reverted event. The goods may already have been shipped — "
        "it is worth contacting the merchant"
    ),
    "alert.owner.webhook_failed": (
        "the webhook was not delivered: event {event} for “{merchant}” "
        "(id {identifier}) was rejected {attempts} times. The last error: "
        "{error}. The seller has been notified, but the cause is systemic — "
        "the address and the signature are worth a look"
    ),
    # --- Админ-пульт: кнопки -------------------------------------------
    "adm.merchants": "👥 Merchants",
    "adm.invoices": "🧾 Payments",
    "adm.unmatched": "⚠️ Unmatched",
    "adm.queue": "📤 Queue",
    "adm.vault": "💼 Our addresses",
    "adm.networks": "⛓ Networks",
    "adm.backup": "💾 Make a backup",
    "adm.backup_running": "Collecting the backup…",
    "adm.backup_done": "Backup: {summary}",
    "adm.backup_failed": "⚠️ The backup was not made: {reason}",
    "adm.refresh": "🔄 Refresh",
    "adm.journal": "🕓 Journal",
    "adm.to_menu": "🏠 Menu",
    "adm.to_console": "🏠 Console",
    "adm.find_by_number": "🔍 By number",
    "adm.bind_to_invoice": "🔗 Bind to invoice",
    "adm.to_list": "◀️ To the list",
    "adm.to_merchant": "◀️ To the merchant",
    "adm.to_addresses": "◀️ To the addresses",
    "adm.cancel": "Cancel",
    "adm.requeue": "🔁 Retry #{number} ({event})",
    "adm.package_choice": "{title} · {invoices} invoices · {price} {currency}",
    "adm.suspend": "⏸ Suspend",
    "adm.resume": "▶️ Resume",
    "adm.credit": "💳 Credit a package",
    "adm.confirm_suspend": "⏸ Yes, suspend",
    "adm.confirm_resume": "▶️ Yes, resume",
    "adm.check_chains": "🔄 Check the chains",
    "adm.check_again": "🔄 Check again",
    "adm.remember_address": "➕ Remember an address",
    "adm.refresh_balances": "🔄 Refresh balances",
    "adm.credit_transfer": "💳 Credit {amount} ({hash}…)",
    "adm.forget": "🗑 Forget",
    "adm.vault_row": "{network} · {title}",
    "adm.unmatched_row": "#{number} · {amount} · {title}",
    # --- Админ-пульт: сводка -------------------------------------------
    "adm.menu.title": "🛠 <b>Invora console</b>",
    "adm.menu.merchants": (
        "👥 Merchants: <b>{total}</b> "
        "(active {active}, suspended {suspended})"
    ),
    "adm.menu.rejected": "👥 Requests rejected: <b>{count}</b>",
    "adm.menu.wallets": "👛 Wallets active: <b>{count}</b>",
    "adm.menu.invoices": (
        "🧾 Invoices in progress: <b>{pending}</b>, paid in total: <b>{paid}</b>"
    ),
    "adm.menu.paid": "📈 Paid in the last day: <b>{day}</b>, in the last week: {week}",
    "adm.menu.volume_title": "💰 <b>Turnover in the last day</b>",
    "adm.menu.volume_line": "   • {amount} {asset} ({network}) — {invoices} {short}",
    "adm.menu.volume_empty": "💰 Turnover in the last day: empty",
    "adm.menu.unmatched": "⚠️ Unmatched: <b>{count}</b>",
    "adm.menu.unmatched_none": "⚠️ Unmatched: none",
    "adm.menu.deliveries": "📤 Deliveries: {pending} queued, <b>{failed}</b> failed",
    "adm.menu.cursors_title": "⛓ <b>Network cursors</b>",
    "adm.menu.cursor_line": "   • {network}: {cursor} ({moment})",
    "adm.menu.no_networks": "⛓ No network has been read yet",
    "adm.menu.actions_title": "🕓 <b>Latest actions</b>",
    "adm.menu.action_line": "   • {action} {target}",
    # --- Админ-пульт: сети ---------------------------------------------
    "adm.networks.title": "⛓ <b>Networks</b>",
    "adm.networks.none_enabled": "⛓ <b>Networks</b>\n\nNo network is enabled.",
    "adm.networks.no_cursor": (
        "{mark} <b>{network}</b>: no cursor, reading has not started{tail}"
    ),
    "adm.networks.head_ok": ", chain head {head}",
    "adm.networks.head_failed": ", the head could NOT be fetched",
    "adm.networks.state": (
        "{mark} <b>{network}</b>: cursor {cursor}{lag}\n   updated {moment}"
    ),
    "adm.networks.lag": ", lagging by <b>{lag}</b>",
    "adm.networks.lag_unknown": ", the head could not be fetched",
    "adm.networks.polling": "Polling the networks…",
    # --- Админ-пульт: мерчанты -----------------------------------------
    "adm.merchants.empty": "👥 <b>Merchants</b>\n\nNone yet.",
    "adm.merchants.title": (
        "👥 <b>Merchants</b> — {total} in total, page {page} of {pages}"
    ),
    "adm.merchants.item": (
        "{mark} <b>{title}</b>\n"
        "   <code>{telegram_id}</code> · {plan} · "
        "{wallets} wallets, {invoices} invoices ({paid} paid)"
    ),
    "adm.merchant.unnamed": "unnamed",
    "adm.merchant.title": "👤 <b>{title}</b>",
    "adm.merchant.telegram": "Telegram: <code>{telegram_id}</code>",
    "adm.merchant.state": "State: {status} · plan: {plan}",
    "adm.merchant.created": "Joined: {moment}",
    "adm.app.title": "🧾 <b>Request</b> — submitted {moment}",
    "adm.app.what": "🧾 What they sell: {value}",
    "adm.app.link": "🔗 Link: {value}",
    "adm.app.flow": "🧵 Flow: {value}",
    "adm.app.empty": "🧾 The request is not filled in: the merchant never sent it.",
    "adm.app.rejected": "⛔️ Rejected: {reason}",
    "adm.merchant.wallets": "👛 Wallets: {count}",
    "adm.merchant.wallet_line": "   {mark} {network}/{asset} <code>{address}</code>",
    "adm.merchant.invoices": "🧾 Invoices: {total}, paid: {paid}",
    "adm.merchant.unmatched": "⚠️ Unmatched: {count}",
    "adm.merchant.balance": "💳 Balance: <b>{amount} {currency}</b>",
    "adm.merchant.ledger_title": "💳 <b>Balance movements</b>",
    "adm.merchant.ledger_line": "   • {kind} {sign}{amount} {currency} — {moment}",
    "adm.merchant.actions_title": "🕓 <b>Actions on this merchant</b>",
    "adm.merchant.action_line": "   • {action} — {moment}",
    "adm.merchant.not_found": "Merchant not found",
    "adm.write": "✉️ Message the merchant",
    "adm.write.prompt": (
        "✉️ <b>Message to the merchant</b>\n\n"
        "Merchant: <b>{title}</b> (<code>{telegram_id}</code>)\n\n"
        "Send the text — it goes to their chat from the bot. Markup is not "
        "carried over: the text is sent as is, so someone else's words cannot "
        "break the message."
    ),
    "adm.write.done": "✅ Sent",
    "adm.write.failed": (
        "⚠️ <b>Not delivered</b>\n\n{reason}\n\n"
        "The text is still in the chat: the merchant may have blocked the bot or "
        "never written to it. Send the message again once they open the chat."
    ),
    "adm.write.too_long": "Too long: up to {limit} characters.",
    "adm.write.empty": "There is nothing to send. Send the text.",
    # --- Админ-пульт: подтверждение опасного действия -------------------
    "adm.confirm.suspend_question": "Suspend?",
    "adm.confirm.resume_question": "Resume?",
    "adm.confirm.suspend_consequence": (
        "The merchant loses access to the bot and the API starts refusing "
        "requests.\n<b>Invoices that are already paid are not affected</b>: "
        "money already on its way will arrive, and its notifications will go out."
    ),
    "adm.confirm.resume_consequence": (
        "Access returns at once, the data has not changed."
    ),
    "adm.confirm.body": (
        "⚠️ <b>{question}</b>\n\n"
        "Merchant: <b>{title}</b> (<code>{telegram_id}</code>)\n\n"
        "{consequence}\n\n"
        "The action goes to the console journal."
    ),
    "adm.status.done": "Done",
    # --- Админ-пульт: очередь заявок на модерацию -----------------------
    "adm.pending": "👥 Requests ({count})",
    "adm.pending.empty": "👥 <b>Moderation requests</b>\n\nNo requests.",
    "adm.pending.title": (
        "👥 <b>Moderation requests</b> — {total} in total, page {page} of {pages}"
    ),
    "adm.pending.item": (
        "<b>#{number}</b> · {title}\n"
        "   <code>{telegram_id}</code> · requested {moment}"
    ),
    "adm.pending.app_what": "\n   🧾 {value}",
    "adm.pending.app_link": "\n   🔗 {value}",
    "adm.pending.app_flow": "\n   🧵 {value}",
    "adm.pending.app_empty": "\n   🧾 the request is not filled in",
    "adm.pending.approve": "✅ Approve #{number}",
    "adm.pending.reject": "⛔️ Reject #{number}",
    "adm.pending.not_found": "Request not found",
    "adm.pending.already": "The request has already been handled",
    "adm.pending.approved": "Approved",
    "adm.pending.rejected_note": (
        "✅ Request <b>#{number}</b> was rejected, the reason was sent to the merchant."
    ),
    "adm.pending.ask_reason": (
        "⛔️ <b>Rejecting the request</b>\n\n"
        "Merchant: <b>{title}</b> (<code>{telegram_id}</code>)\n\n"
        "Send the reason for the rejection. It goes to the merchant and to the "
        "journal: a rejection without a reason explains nothing and the person "
        "cannot tell what to fix."
    ),
    "adm.pending.reason_empty": (
        "The reason cannot be empty. Send the text — without it the rejection "
        "explains nothing."
    ),
    "moderation.approved": (
        "✅ <b>Your request is approved</b>\n\n"
        "The service owner has opened access for you. You can start: add "
        "a wallet and issue your first invoice."
    ),
    "moderation.rejected": (
        "⛔️ <b>Your request is rejected</b>\n\n"
        "Reason: {reason}\n\n"
        "Fix the request and send it again — that is allowed."
    ),
    "adm.notice.application": (
        "🆕 <b>New request</b>\n\n"
        "Merchant: <b>{title}</b> (<code>{telegram_id}</code>)\n\n"
        "🧾 What they sell: {what}\n"
        "🔗 Link: {link}\n"
        "🧵 Flow: {flow}"
    ),
    "adm.notice.application_updated": (
        "✏️ <b>Request updated</b>\n\n"
        "Merchant: <b>{title}</b> (<code>{telegram_id}</code>)\n\n"
        "🧾 What they sell: {what}\n"
        "🔗 Link: {link}\n"
        "🧵 Flow: {flow}"
    ),
    "adm.notice.application_open": "📥 Request queue",
    "adm.notice.new_merchant": (
        "🆕 <b>New merchant</b>\n\n"
        "{title} (<code>{telegram_id}</code>) started onboarding.\n"
        "<i>No request yet — a separate notification will come when it is "
        "filled in.</i>"
    ),
    "adm.digest.title": "🗂 <b>Requests waiting for a decision</b>",
    "adm.digest.submitted": "With a filled-in request: <b>{count}</b>",
    "adm.digest.started": "Opened the bot but did not fill it in: {count}",
    "adm.digest.oldest": "The oldest — since {moment}",
    "adm.digest.hint": "<i>Open: “🛠 Console” → “👥 Requests”.</i>",
    # --- Админ-пульт: инвойсы ------------------------------------------
    "adm.invoices.empty": "🧾 <b>Invoices</b>\n\nNone yet.",
    "adm.invoices.title": "🧾 <b>Invoices</b> — {total} in total, page {page} of {pages}",
    "adm.invoices.item": (
        "{mark} <code>{invoice}</code> — {amount} {asset} ({network})\n"
        "   {owner} · received {received} · {status} · {moment}"
    ),
    "adm.invoice.not_found": "No invoice with this number was found.",
    "adm.invoice.find_prompt": (
        "🔍 <b>Find an invoice</b>\n\n"
        "Send the invoice number — the one the merchant sees."
    ),
    # --- Админ-пульт: несопоставленные ---------------------------------
    "adm.unmatched.empty": (
        "⚠️ <b>Unmatched</b>\n\nEmpty: every incoming transfer has been sorted out."
    ),
    "adm.unmatched.title": (
        "⚠️ <b>Unmatched</b> — {total} in total, page {page} of {pages}"
    ),
    "adm.unmatched.intro": (
        "<i>Money sitting on merchant addresses. Binding credits it to an invoice.</i>"
    ),
    "adm.unmatched.item": (
        "<b>#{number}</b> — {amount} {asset} ({network})\n   {owner} · {moment}"
    ),
    "adm.unmatched.comment": "\n   💬 <i>{comment}</i>",
    "adm.unmatched.card_title": "⚠️ <b>Transfer #{number}</b>",
    "adm.unmatched.merchant": "Merchant: <b>{title}</b>",
    "adm.unmatched.amount": "Amount: <b>{amount} {asset}</b> ({network})",
    "adm.unmatched.from": "From: <code>{address}</code>",
    "adm.unmatched.tx": "tx: <code>{tx}</code>, block {block}",
    "adm.unmatched.when": "When: {moment}",
    "adm.unmatched.payer_wrote": "💬 The payer wrote: <i>{comment}</i>",
    "adm.unmatched.bind_hint": (
        "Send the invoice number of this same merchant to credit the transfer."
    ),
    "adm.unmatched.await_invoice": (
        "\n\n🔗 Waiting for the invoice number of this same merchant."
    ),
    "adm.unmatched.bind_retry": "{error}\n\nSend another number or press “Cancel”.",
    "adm.unmatched.bound": (
        "✅ Transfer <b>#{number}</b> credited to the invoice "
        "<code>{invoice}</code> ({kind})."
    ),
    "adm.unmatched.not_found": "Transfer not found",
    # --- Админ-пульт: очередь вебхуков ---------------------------------
    "adm.queue.title": "📤 <b>Webhook queue</b>",
    "adm.queue.pending": "Queued: <b>{count}</b>",
    "adm.queue.delivered": "Delivered: {count}",
    "adm.queue.failed": "Failed: <b>{count}</b>",
    "adm.queue.oldest": "Oldest in the queue: {moment}",
    "adm.queue.errors_title": "❌ <b>Latest errors</b>",
    "adm.queue.status_code": "code {code}",
    "adm.queue.no_reason": "no reason recorded",
    "adm.queue.error_line": "• <code>{event}</code> — {owner}\n   {attempt} attempts, {reason}",
    "adm.queue.no_errors": "No errors.",
    "adm.queue.requeued": "Queued again",
    # --- Админ-пульт: наши адреса --------------------------------------
    "adm.vault.title": "💼 <b>Our addresses</b>",
    "adm.vault.business_title": "<b>Recorded business income</b>",
    "adm.vault.business_line": "   • {amount} {currency}",
    "adm.vault.empty": (
        "No addresses yet. Add the address you receive your own payments at — "
        "and its balance will be visible here instead of in a block explorer."
    ),
    "adm.vault.row_title": "{mark} <b>{title}</b>",
    "adm.vault.row_address": "   <code>{address}</code>",
    "adm.vault.accepted_note": "   💰 {amount} {symbol}",
    "adm.vault.native_note": (
        "   ⛽ {amount} {symbol} <i>— native coin, for fees only</i>"
    ),
    "adm.vault.row_empty": "   💰 empty",
    "adm.vault.footer": (
        "<i>We accept USDT (on Solana — USDT and USDC): that is what counts as "
        "payment. The native coin is shown separately — it is needed for fees "
        "only and is never part of a payment.\n"
        "Balances are read from the network every time the screen is opened. "
        "The service cannot send funds: it holds no keys to the addresses.</i>"
    ),
    "adm.vault.card_title": "💼 <b>{title}</b>",
    "adm.vault.card_network": "Network: {network}",
    "adm.vault.card_address": "Address: <code>{address}</code>",
    "adm.vault.card_balance_title": "<b>On the address now</b>",
    "adm.vault.card_balance_failed": "The balance could not be read.",
    "adm.vault.card_transfers_title": "<b>Transfers in the last hour</b>",
    "adm.vault.card_no_transfers": "Nothing has arrived.",
    "adm.vault.card_transfer_line": (
        "   {index}. {amount} {symbol} · block {block}\n"
        "      from <code>{address}</code>"
    ),
    "adm.vault.ask_address": (
        "➕ <b>Remembering an address in the {network} network</b>\n\n"
        "Send the address. It is checked by the same code as a merchant "
        "wallet: an address the worker cannot parse is useless to keep in memory."
    ),
    "adm.vault.ask_label": (
        "🏷 <b>How should the address be labelled?</b>\n\n"
        "Network: {network}\n"
        "Address: <code>{address}</code>\n\n"
        "The label is there so that in a month you do not have to work out "
        "what this address was. For example: “Receiving payments for packages”."
    ),
    "adm.vault.ask_kind": (
        "❓ <b>Whose address is this?</b>\n\n"
        "Network: {network}\n\n"
        "The answer decides whether incoming money may be recorded as business "
        "income: transfers to a merchant address are not our income."
    ),
    "adm.vault.choose_network": "➕ <b>Remember an address</b>\n\nChoose a network.",
    "adm.vault.address_rejected": (
        "⚠️ The address was not accepted: {error}\n\n"
        "Send another address or press “Cancel”."
    ),
    "adm.vault.address_not_found": "Address not found",
    "adm.vault.reading_chain": "Reading the chain…",
    "adm.vault.list_stale": "The list is stale, open the address again",
    "adm.vault.transfer_gone": "The transfer is not in the list, open the address again",
    "adm.vault.not_ours": "This is not our address: it cannot be credited to income",
    "adm.vault.remembered": (
        "✅ Address remembered: <b>{title}</b>\n<code>{address}</code>\n\n{note}"
    ),
    "adm.vault.remembered_ours": (
        "It also became the address for package payments: in this network a "
        "package can now be bought with crypto."
    ),
    "adm.vault.remembered_other": (
        "The balance will appear on the “Our addresses” screen."
    ),
    "adm.vault.credited": "Credited",
    "adm.vault.credited_note": (
        "💳 Credited to business income: <b>{amount} {currency}</b>."
    ),
    "adm.vault.forgotten": "Forgotten",
    "adm.vault.forgotten_note": "🗑 Address <code>{address}</code> removed from memory.",
    # --- Админ-пульт: журнал -------------------------------------------
    "adm.journal.empty": (
        "🕓 <b>Action journal</b>\n\nEmpty: nothing has been done in the console yet."
    ),
    "adm.journal.title": "🕓 <b>Action journal</b>",
    "adm.journal.line": "• {moment} — {actor}: <b>{action}</b>",
    # --- Админ-пульт: начисление пакета и служебное ---------------------
    "adm.package.choose": (
        "<b>💳 Credit a package</b>\n\n"
        "Merchant: <b>{title}</b>\n"
        "Choose a package — the amount comes from the price list:"
    ),
    "adm.package.not_found": "Package not found",
    "adm.package.credited": "Credited",
    "adm.package.credited_note": (
        "✅ Credited: <b>{title}</b> — {price} USDT\nMerchant: <b>{merchant}</b>"
    ),
    "adm.package.movement": "package “{title}” ({invoices} invoices), manually",
    "adm.audit.via_console": "via the console",
    "error.internal": (
        "⚠️ <b>Internal error</b>\n\n"
        "The action was not completed: the failure is on our side and it is "
        "written to the log. Try again; if it repeats, write to the service owner."
    ),
}
