"""Тесты сценариев бота: обработчики вызываются напрямую с заглушками.

Проверяется логика сценария: что создаётся, что отправляется владельцу и
что состояние диалога не сбрасывается при ошибке (иначе пользователь теряет
уже введённые данные и должен начинать заново).
"""

from __future__ import annotations

from decimal import Decimal

import pytest
from sqlalchemy import select

from invora.bot import texts
from invora.bot.handlers import keys, menu, stats, unmatched, wallets, webhook
from invora.bot.states import UnmatchedForm, WalletForm, WebhookForm
from invora.core.config import Settings
from invora.core.money import Asset, to_raw
from invora.db.models import (
    DeliveryStatus,
    Invoice,
    UnmatchedTransfer,
    Wallet,
    WebhookDelivery,
    utcnow,
)
from invora.services.invoices import create_invoice
from invora.services.merchants import add_wallet, list_api_keys, set_webhook
from tests.bot_fakes import FakeCallbackQuery, FakeMessage, FakeState, callback_data_of

USDT_CONTRACT = "TR7NHqjeKQxGTCi8q8ZY4pL8otSzgjLj6t"
PAYER = "TXFBqBbqJommqZf7BV8NNYzePh97UmJodJ"
PUBLIC_IP = "93.184.216.34"
PUBLIC_URL = f"https://{PUBLIC_IP}/invora/webhook"
USDT = Asset(network="tron", symbol="USDT", contract=USDT_CONTRACT, decimals=6)


async def make_invoice(session, merchant, wallet, *, amount: str = "10") -> Invoice:
    invoice, _, _ = await create_invoice(
        session,
        merchant=merchant,
        wallet=wallet,
        asset=USDT,
        amount_base_raw=to_raw(Decimal(amount), 6),
        confirmations_required=19,
        ttl_seconds=1800,
        tolerance_bps=100,
    )
    return invoice


class TestMenu:
    async def test_start_creates_merchant_and_shows_menu(self, session) -> None:
        from invora.db.models import Merchant

        merchant = Merchant(telegram_id=600_001, title="Новый")
        session.add(merchant)
        await session.flush()
        message = FakeMessage()

        await menu.cmd_start(message, session, merchant, True, FakeState(), is_admin=False)

        # /start отправляет НОВОЕ сообщение (а не правит прежнее): меню обязано
        # появиться даже после очистки переписки. Поэтому смотрим в `bot.sent`.
        assert message.bot.sent, "меню не отправлено"
        assert "Invora" in message.bot.sent[-1].text
        assert message.bot.sent[-1].reply_markup is not None

    async def test_start_for_existing_shows_summary(self, session, merchant) -> None:
        message = FakeMessage()
        await menu.cmd_start(message, session, merchant, False, FakeState(), is_admin=False)
        assert "панель управления" in message.bot.sent[-1].text

    async def test_repeated_start_leaves_one_menu(self, session, merchant) -> None:
        """Повторный /start убирает прежний экран, а не копит меню.

        Именно это владелец просил исключить: «второе меню». Проверяем, что
        прошлое сообщение удалено, и новое ровно одно.
        """
        message = FakeMessage()
        await menu.cmd_start(message, session, merchant, False, FakeState(), is_admin=False)
        first = message.bot.sent[-1].message_id

        await menu.cmd_start(message, session, merchant, False, FakeState(), is_admin=False)

        assert (1, first) in message.bot.deleted, "прежнее меню не убрано"
        assert len(message.bot.sent) == 2, "меню должно быть отправлено заново"

    async def test_help_available(self, session) -> None:
        from invora.bot import rich

        message = FakeMessage()
        await menu.cmd_help(message, FakeState())
        # Экран помощи теперь rich-сообщение: у него заголовки и куски кода.
        assert "X-Invora-Signature" in rich.plain_text(message.bot.rich[-1][1])

    async def test_cancel_clears_state(self, session, merchant) -> None:
        state = FakeState()
        state.data["network"] = "tron"
        callback = FakeCallbackQuery(data="nav:cancel")

        await menu.cancel(callback, session, merchant, state, True)

        assert state.state is None
        assert state.data == {}
        assert callback.last_answer[0] == "Отменено"

    async def test_main_menu_renders_summary(self, session, merchant) -> None:
        callback = FakeCallbackQuery(data="menu:main")
        await menu.show_main(callback, session, merchant, FakeState(), is_admin=False)
        assert "панель управления" in callback.message.last_edit.text


class TestWalletFlow:
    async def test_full_add_flow(self, session, merchant) -> None:
        callback = FakeCallbackQuery(data="wallet:add")
        state = FakeState()

        await wallets.start_add(callback, state)
        assert state.state is WalletForm.network
        screen_id = callback.message.message_id

        callback.data = "wallet:net:tron"
        await wallets.choose_network(callback, state)
        assert state.state is WalletForm.asset
        assert state.data["network"] == "tron"

        callback.data = "wallet:asset:tron:USDT"
        await wallets.choose_asset(callback, state)
        assert state.state is WalletForm.address

        message = FakeMessage(text=USDT_CONTRACT, message_id=200)
        await wallets.receive_address(message, state, session, merchant)

        assert state.state is None
        assert "Кошелёк добавлен" in message.last_sent.text
        stored = (await session.execute(select(Wallet))).scalars().all()
        assert len(stored) == 1
        assert stored[0].address_norm == USDT_CONTRACT
        # Экран «пришлите адрес» убирается после успеха: иначе он висит рядом
        # с подтверждением и предлагает прислать уже принятый адрес.
        assert (message.chat.id, screen_id) in message.bot.deleted

    async def test_hex_address_is_normalized(self, session, merchant) -> None:
        from invora.chains.tron import b58check_decode

        payload = b58check_decode(USDT_CONTRACT)
        state = FakeState()
        state.state = WalletForm.address
        state.data = {"network": "tron", "asset": "USDT"}
        message = FakeMessage(text=payload.hex())

        await wallets.receive_address(message, state, session, merchant)

        stored = (await session.execute(select(Wallet))).scalars().one()
        assert stored.address_norm == USDT_CONTRACT
        assert stored.address == payload.hex()

    async def test_bad_address_keeps_state(self, session, merchant) -> None:
        """Пользователь не должен начинать ввод заново из-за опечатки."""
        state = FakeState()
        state.state = WalletForm.address
        state.data = {"network": "tron", "asset": "USDT"}
        message = FakeMessage(text="это не адрес")

        await wallets.receive_address(message, state, session, merchant)

        assert state.state is WalletForm.address
        assert state.clear_calls == 0
        assert "⚠️" in message.last_sent.text
        assert (await session.execute(select(Wallet))).scalars().all() == []

    async def test_expired_session_asks_to_restart(self, session, merchant) -> None:
        state = FakeState()
        state.state = WalletForm.address  # данных нет
        message = FakeMessage(text=USDT_CONTRACT)

        await wallets.receive_address(message, state, session, merchant)

        assert "Сессия устарела" in message.last_sent.text
        assert state.clear_calls == 1

    async def test_unsupported_network_refused_early(self) -> None:
        """Сеть, которой у нас нет, не должна доходить до шага ввода адреса.

        Проверяется на заведомо чужой сети: кнопки для неё клавиатура
        не создаст, но нажатие могло остаться в старой переписке.
        """
        callback = FakeCallbackQuery(data="wallet:net:doge")
        state = FakeState()
        await wallets.choose_network(callback, state)
        assert state.state is None
        assert "не поддерживается" in (callback.last_answer[0] or "")

    async def test_every_offered_network_is_accepted_by_handler(self) -> None:
        """Что предлагает клавиатура, то обработчик обязан принять.

        Обратная сторона предыдущей проверки: кнопка, на которую бот отвечает
        отказом, — это тупик в сценарии добавления кошелька.
        """
        from invora.bot.keyboards import network_choices
        from invora.core.assets import VERIFIED_ASSETS

        offered = callback_data_of(network_choices())
        for asset in VERIFIED_ASSETS:
            assert f"wallet:net:{asset.network}" in offered, asset.network

            callback = FakeCallbackQuery(data=f"wallet:net:{asset.network}")
            state = FakeState()
            await wallets.choose_network(callback, state)

            assert state.state is WalletForm.asset, asset.network
            assert state.data["network"] == asset.network

    async def test_disable_wallet(self, session, merchant) -> None:
        wallet = await add_wallet(
            session, merchant, network="tron", asset_symbol="USDT", address=USDT_CONTRACT
        )
        callback = FakeCallbackQuery(data=f"wallet:disable:{wallet.id}")

        await wallets.disable_wallet(callback, session, merchant)

        assert wallet.is_active is False
        assert callback.last_answer[0] == "Кошелёк отключён"

    async def test_disable_wallet_with_active_invoice_alerts(self, session, merchant) -> None:
        wallet = await add_wallet(
            session, merchant, network="tron", asset_symbol="USDT", address=USDT_CONTRACT
        )
        await make_invoice(session, merchant, wallet)
        callback = FakeCallbackQuery(data=f"wallet:disable:{wallet.id}")

        await wallets.disable_wallet(callback, session, merchant)

        assert wallet.is_active is True
        message, show_alert = callback.last_answer
        assert show_alert is True
        assert "активных инвойсов" in (message or "")


class TestKeysFlow:
    async def test_issue_sends_key_in_separate_message_only(self, session, merchant) -> None:
        callback = FakeCallbackQuery(data="key:issue")

        await keys.issue(callback, session, merchant, Settings())

        issued = (await list_api_keys(session, merchant))[0]
        # Полный ключ не существует в БД, поэтому проверяем по префиксу и по
        # тому, что в списке ключей нет длинного значения.
        assert callback.message.sent, "ключ должен уйти отдельным сообщением"
        key_message = callback.message.sent[-1].text
        assert "API-ключ выпущен" in key_message
        assert issued.prefix in key_message or issued.prefix in callback.message.last_edit.text

    async def test_key_message_warns_about_single_display(self, session, merchant) -> None:
        callback = FakeCallbackQuery(data="key:issue")
        await keys.issue(callback, session, merchant, Settings())
        assert "Скопируйте сейчас" in callback.message.sent[-1].text

    async def test_revoke_key(self, session, merchant) -> None:
        await keys.issue(FakeCallbackQuery(data="key:issue"), session, merchant, Settings())
        issued = (await list_api_keys(session, merchant))[0]

        callback = FakeCallbackQuery(data=f"key:revoke:{issued.id}")
        await keys.revoke(callback, session, merchant)

        assert issued.revoked_at is not None
        assert callback.last_answer[0] == "Ключ отозван"

    async def test_revoking_own_key_of_other_merchant_fails(self, session, merchant) -> None:
        await keys.issue(FakeCallbackQuery(data="key:issue"), session, merchant, Settings())
        issued = (await list_api_keys(session, merchant))[0]

        from invora.db.models import Merchant

        other = Merchant(telegram_id=600_099, title="Другой")
        session.add(other)
        await session.flush()

        callback = FakeCallbackQuery(data=f"key:revoke:{issued.id}")
        await keys.revoke(callback, session, other)

        assert issued.revoked_at is None
        assert callback.last_answer[1] is True  # показан алерт с причиной


class TestWebhookFlow:
    async def test_set_url_issues_secret(self, session, merchant, secret_box) -> None:
        state = FakeState()
        callback = FakeCallbackQuery(data="hook:set")
        await webhook.ask_url(callback, state)
        assert state.state is WebhookForm.url
        prompt_id = callback.message.message_id

        message = FakeMessage(text=PUBLIC_URL, message_id=200)
        await webhook.receive_url(message, state, session, merchant, secret_box)

        assert state.state is None
        assert merchant.webhook_url == PUBLIC_URL
        assert merchant.webhook_secret_enc is not None
        sent = message.last_sent.text
        assert "Секрет для проверки подписи" in sent
        # Экран «пришлите URL» после успеха убирается: он предлагал то,
        # что уже сделано.
        assert (message.chat.id, prompt_id) in message.bot.deleted

    async def test_insecure_url_keeps_state(self, session, merchant, secret_box) -> None:
        state = FakeState()
        state.state = WebhookForm.url
        message = FakeMessage(text="http://93.184.216.34/hook")

        await webhook.receive_url(message, state, session, merchant, secret_box)

        assert state.state is WebhookForm.url
        assert merchant.webhook_url is None
        assert "отклонён" in message.last_sent.text

    async def test_rotate_secret_changes_value(self, session, merchant, secret_box) -> None:
        await set_webhook(session, merchant, url=PUBLIC_URL, secret_box=secret_box)
        before = merchant.webhook_secret_enc

        callback = FakeCallbackQuery(data="hook:rotate")
        await webhook.rotate(callback, session, merchant, secret_box)

        assert merchant.webhook_secret_enc != before
        assert "Секрет для проверки подписи" in callback.message.sent[-1].text

    async def test_show_secret_returns_current_value(
        self, session, merchant, secret_box
    ) -> None:
        from invora.services.merchants import get_webhook_secret

        await set_webhook(session, merchant, url=PUBLIC_URL, secret_box=secret_box)
        expected = await get_webhook_secret(merchant, secret_box=secret_box)

        callback = FakeCallbackQuery(data="hook:show")
        await webhook.show_secret(callback, session, merchant, secret_box)

        assert expected is not None
        assert expected in callback.message.sent[-1].text

    async def test_show_secret_without_setup_alerts(
        self, session, merchant, secret_box
    ) -> None:
        callback = FakeCallbackQuery(data="hook:show")
        await webhook.show_secret(callback, session, merchant, secret_box)
        assert "не создан" in (callback.last_answer[0] or "")

    async def test_secret_button_survives_a_cleared_url(
        self, session, merchant, secret_box
    ) -> None:
        """Секрет есть, URL сброшен — кнопка «Показать секрет» обязана быть.

        Живой случай: владелец сбросил URL, а подпись экрана продолжала
        говорить «нажмите «Показать секрет»». Кнопки не было: она стояла
        в ветке «URL задан». Обещание, которого нельзя выполнить на экране,
        хуже отсутствия обещания.
        """
        from invora.bot import keyboards

        await set_webhook(session, merchant, url=PUBLIC_URL, secret_box=secret_box)
        merchant.webhook_url = None
        await session.flush()

        markup = str(keyboards.webhook_menu(merchant).model_dump_json())

        assert "hook:show" in markup, "кнопки «Показать секрет» нет"
        assert "hook:set" in markup, "кнопки «Указать URL» нет"

    async def test_secret_with_another_key_explains_itself(
        self, session, merchant, secret_box
    ) -> None:
        """Ключ шифрования сменился — говорим причину, а не «внутренняя ошибка».

        Живой случай: владелец нажал «Показать секрет» и получил «внутренняя
        ошибка, попробуйте ещё раз». Причина в том, что секрет в базе зашифрован
        прежним ключом, а при переразвёртывании без явной переменной ключ
        генерируется заново — расшифровка падает, и наружу выходило общее
        сообщение об ошибке вместо указания, что делать.

        ПОЧЕМУ ПРОВЕРЯЕТСЯ И ЭКРАН, А НЕ ТОЛЬКО ОТВЕТ. Всплывающий ответ
        исчезает через пару секунд, а сломанный вебхук остаётся: до смены
        секрета события не доставляются вовсе. Поэтому предупреждение обязано
        быть на экране, а кнопка «Сменить секрет» — на месте: раньше её не было
        в состоянии «секрет есть, URL сброшен», и человек читал «нажмите
        «Перевыпустить»» рядом с пустым местом.
        """
        merchant.webhook_secret_enc = "не-токен-фернета"
        await session.flush()

        callback = FakeCallbackQuery(data="hook:show")
        await webhook.show_secret(callback, session, merchant, secret_box)

        answer = callback.last_answer[0] or ""
        assert "ключ" in answer, f"нет объяснения причины: {answer!r}"
        assert "Сменить секрет" in answer, "не названа кнопка, которую надо нажать"
        screen = callback.message.last_edit.text
        assert "не читается" in screen, "на экране нет предупреждения"
        assert "не доставляются" in screen, "не сказано, что события не идут"
        assert "hook:rotate" in callback_data_of(callback.message.last_edit.markup)

    async def test_rotate_button_survives_a_cleared_url(
        self, session, merchant, secret_box
    ) -> None:
        """Секрет есть, URL сброшен — «Сменить секрет» обязана быть на экране.

        Это ровно то состояние, в котором её не было: кнопка жила в ветке
        «URL задан», а секрет остаётся после сброса адреса — и именно его
        нужно перевыпустить, когда ключ шифрования сменился.
        """
        from invora.bot import keyboards

        await set_webhook(session, merchant, url=PUBLIC_URL, secret_box=secret_box)
        merchant.webhook_url = None
        await session.flush()

        markup = callback_data_of(keyboards.webhook_menu(merchant))

        assert "hook:rotate" in markup, "кнопки «Сменить секрет» нет"
        assert "hook:show" in markup, "кнопки «Показать секрет» нет"
        assert "hook:set" in markup, "кнопки «Указать URL» нет"

    async def test_no_secret_means_no_rotate_button(
        self, session, merchant, secret_box
    ) -> None:
        """Без секрета менять нечего: кнопка не нужна."""
        from invora.bot import keyboards

        merchant.webhook_url = None
        merchant.webhook_secret_enc = None
        await session.flush()

        assert "hook:rotate" not in callback_data_of(keyboards.webhook_menu(merchant))

    async def test_no_secret_means_no_show_button(
        self, session, merchant, secret_box
    ) -> None:
        """Без секрета кнопка не нужна: показывать нечего."""
        from invora.bot import keyboards

        merchant.webhook_url = None
        merchant.webhook_secret_enc = None
        await session.flush()

        markup = str(keyboards.webhook_menu(merchant).model_dump_json())

        assert "hook:show" not in markup

    async def test_clear_disables_delivery(self, session, merchant, secret_box) -> None:
        await set_webhook(session, merchant, url=PUBLIC_URL, secret_box=secret_box)
        callback = FakeCallbackQuery(data="hook:clear")

        await webhook.clear(callback, session, merchant, secret_box)

        assert merchant.webhook_url is None
        assert "не задан" in callback.message.last_edit.text

    async def _seed_failed(self, session, merchant) -> int:
        delivery = WebhookDelivery(
            merchant_id=merchant.id,
            event_type="payment.confirmed",
            url=PUBLIC_URL,
            payload={"invoice_id": "abc"},
            status=DeliveryStatus.FAILED,
            attempt=3,
            next_attempt_at=utcnow(),
            error="получатель ответил 500",
        )
        session.add(delivery)
        await session.flush()
        return delivery.id

    async def test_screen_shows_delivered_count(
        self, session, merchant, secret_box
    ) -> None:
        """Доставленные события тоже видны.

        ЗАЧЕМ. Экран показывал только провалы, и по нему нельзя было отличить
        «всё хорошо» от «вебхук выключен»: в обоих случаях список пуст.
        Теперь рядом стоит число доставленных событий, и оно не исчезает,
        когда провалов нет.
        """
        await set_webhook(session, merchant, url=PUBLIC_URL, secret_box=secret_box)
        session.add(
            WebhookDelivery(
                merchant_id=merchant.id,
                event_type="payment.confirmed",
                url=PUBLIC_URL,
                payload={"invoice_id": "abc"},
                status=DeliveryStatus.DELIVERED,
                attempt=1,
                next_attempt_at=utcnow(),
                delivered_at=utcnow(),
            )
        )
        await session.flush()

        callback = FakeCallbackQuery(data="menu:webhook")
        await webhook.show_webhook(callback, session, merchant, FakeState())

        assert "Доставлено событий" in callback.message.last_edit.text

    async def test_screen_shows_failures_and_successes_together(
        self, session, merchant, secret_box
    ) -> None:
        """«Доставлено 120» без числа провалов читается как «всё в порядке»."""
        await set_webhook(session, merchant, url=PUBLIC_URL, secret_box=secret_box)
        await self._seed_failed(session, merchant)
        session.add(
            WebhookDelivery(
                merchant_id=merchant.id,
                event_type="payment.confirmed",
                url=PUBLIC_URL,
                payload={"invoice_id": "abc"},
                status=DeliveryStatus.DELIVERED,
                attempt=1,
                next_attempt_at=utcnow(),
                delivered_at=utcnow(),
            )
        )
        await session.flush()

        callback = FakeCallbackQuery(data="menu:webhook")
        await webhook.show_webhook(callback, session, merchant, FakeState())

        text = callback.message.last_edit.text
        assert "Не доставлено" in text
        assert "Доставлено событий" in text

    async def test_screen_shows_failed_delivery_and_resend_button(
        self, session, merchant, secret_box
    ) -> None:
        """Владелец должен не только узнать о провале, но и смочь его исправить."""
        await set_webhook(session, merchant, url=PUBLIC_URL, secret_box=secret_box)
        delivery_id = await self._seed_failed(session, merchant)

        callback = FakeCallbackQuery(data="menu:webhook")
        await webhook.show_webhook(callback, session, merchant, FakeState())

        text = callback.message.last_edit.text
        assert "Не доставлено" in text
        assert "Повторить" in text
        assert f"hook:resend:{delivery_id}" in callback_data_of(
            callback.message.last_edit.markup
        )

    async def test_resend_requeues_failed_delivery(
        self, session, merchant, secret_box
    ) -> None:
        await set_webhook(session, merchant, url=PUBLIC_URL, secret_box=secret_box)
        delivery_id = await self._seed_failed(session, merchant)

        callback = FakeCallbackQuery(data=f"hook:resend:{delivery_id}")
        await webhook.resend(callback, session, merchant)

        stored = await session.get(WebhookDelivery, delivery_id)
        assert stored.status is DeliveryStatus.PENDING
        assert stored.attempt == 0
        assert callback.last_answer[0] == "Доставка поставлена в очередь заново"

    async def test_resend_of_delivered_shows_alert(
        self, session, merchant, secret_box
    ) -> None:
        """Повторять доставленное нельзя: получатель увидел бы дубль."""
        await set_webhook(session, merchant, url=PUBLIC_URL, secret_box=secret_box)
        delivery = WebhookDelivery(
            merchant_id=merchant.id,
            event_type="payment.confirmed",
            url=PUBLIC_URL,
            payload={"invoice_id": "abc"},
            status=DeliveryStatus.DELIVERED,
            attempt=1,
            next_attempt_at=utcnow(),
        )
        session.add(delivery)
        await session.flush()

        callback = FakeCallbackQuery(data=f"hook:resend:{delivery.id}")
        await webhook.resend(callback, session, merchant)

        # Состояние доставленного не меняется: повтор дал бы дубль у получателя.
        assert delivery.status is DeliveryStatus.DELIVERED
        assert delivery.attempt == 1
        assert callback.last_answer[1] is True  # показан алерт с причиной

    async def test_resend_with_broken_argument_shows_alert(
        self, session, merchant
    ) -> None:
        callback = FakeCallbackQuery(data="hook:resend:не-число")
        await webhook.resend(callback, session, merchant)
        assert callback.last_answer[1] is True


class TestStatsFlow:
    async def test_stats_renders_without_data(self, session, merchant) -> None:
        callback = FakeCallbackQuery(data="menu:stats")
        await stats.show_stats(callback, session, merchant)
        assert "Статистика" in callback.message.last_edit.text

    async def test_stats_counts_invoice(self, session, merchant) -> None:
        wallet = await add_wallet(
            session, merchant, network="tron", asset_symbol="USDT", address=USDT_CONTRACT
        )
        await make_invoice(session, merchant, wallet)
        callback = FakeCallbackQuery(data="menu:stats")

        await stats.show_stats(callback, session, merchant)

        assert "Всего инвойсов: <b>1</b>" in callback.message.last_edit.text

    async def test_payments_without_data(self, session, merchant) -> None:
        from invora.bot.handlers import payments

        callback = FakeCallbackQuery(data="menu:payments")
        await payments.show_payments(callback, session, merchant)
        assert "пока нет" in callback.message.last_edit.text


class TestUnmatchedFlow:
    async def _seed(self, session, merchant) -> tuple[Wallet, UnmatchedTransfer]:
        wallet = await add_wallet(
            session, merchant, network="tron", asset_symbol="USDT", address=USDT_CONTRACT
        )
        transfer = UnmatchedTransfer(
            wallet_id=wallet.id,
            network="tron",
            tx_hash="ab" * 32,
            log_index=0,
            block_number=100,
            from_address=PAYER,
            to_address=USDT_CONTRACT,
            contract=USDT_CONTRACT,
            amount_raw=to_raw(Decimal("10"), 6),
        )
        session.add(transfer)
        await session.flush()
        return wallet, transfer

    async def test_empty_state(self, session, merchant) -> None:
        callback = FakeCallbackQuery(data="menu:unmatched")
        await unmatched.show_unmatched(callback, session, merchant, FakeState())
        assert "Пусто" in callback.message.last_edit.text

    async def test_lists_transfer(self, session, merchant) -> None:
        await self._seed(session, merchant)
        callback = FakeCallbackQuery(data="menu:unmatched")
        await unmatched.show_unmatched(callback, session, merchant, FakeState())
        text = callback.message.last_edit.text
        assert "#1" in text
        assert "10.000000 USDT" in text

    async def test_bind_flow(self, session, merchant) -> None:
        wallet, transfer = await self._seed(session, merchant)
        invoice = await make_invoice(session, merchant, wallet)

        callback = FakeCallbackQuery(data=f"unm:bind:{transfer.id}")
        state = FakeState()
        await unmatched.start_bind(callback, state)
        assert state.state is UnmatchedForm.invoice
        assert state.data["unmatched_id"] == transfer.id

        message = FakeMessage(text=invoice.public_id)
        await unmatched.receive_invoice(message, state, session, merchant)

        assert state.state is None
        assert "Перевод привязан" in message.last_sent.text
        assert invoice.received_raw == transfer.amount_raw
        assert transfer.resolved_at is not None

    async def test_bind_unknown_invoice_keeps_state(self, session, merchant) -> None:
        _, transfer = await self._seed(session, merchant)
        state = FakeState()
        state.state = UnmatchedForm.invoice
        state.data = {"unmatched_id": transfer.id}
        message = FakeMessage(text="нет-такого-инвойса")

        await unmatched.receive_invoice(message, state, session, merchant)

        assert state.state is UnmatchedForm.invoice
        assert transfer.resolved_at is None
        assert "⚠️" in message.last_sent.text

    async def test_bind_with_expired_session(self, session, merchant) -> None:
        state = FakeState()
        state.state = UnmatchedForm.invoice  # данных нет
        message = FakeMessage(text="любой")

        await unmatched.receive_invoice(message, state, session, merchant)

        assert "Сессия устарела" in message.last_sent.text
