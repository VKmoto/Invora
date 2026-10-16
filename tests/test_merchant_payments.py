"""Платежи и счета: список, поиск по номеру, карточка счёта.

Главное свойство, которое здесь проверяется: **чужой счёт не открывается**.
Счета мерчантов лежат в одной таблице, и поиск по номеру — первое место, где
ошибка в фильтре показала бы одному мерчанту адрес кошелька и суммы другого.
"""

from __future__ import annotations

from datetime import timedelta
from decimal import Decimal

import pytest
from sqlalchemy import select

from invora.bot import texts
from invora.bot.handlers import payments as handler
from invora.bot.states import InvoiceForm
from invora.core.config import Settings
from invora.core.money import Asset, to_raw
from invora.db.models import (
    Invoice,
    InvoiceStatus,
    Merchant,
    Transaction,
    TransactionStatus,
    utcnow,
)
from invora.services.invoices import (
    INVOICE_SOURCE_API,
    INVOICE_SOURCE_BOT,
    INVOICE_SOURCE_BOT_TEST,
    create_invoice,
    manual_invoices_count,
)
from invora.services.merchants import (
    MerchantError,
    add_wallet,
    invoice_card,
    invoice_card_by_public_id,
    payments_count,
    recent_payments,
)
from tests.bot_fakes import FakeCallbackQuery, FakeMessage, FakeState, callback_data_of

USDT_CONTRACT = "TR7NHqjeKQxGTCi8q8ZY4pL8otSzgjLj6t"
USDT = Asset(network="tron", symbol="USDT", contract=USDT_CONTRACT, decimals=6)
PAYER = "TXFBqBbqJommqZf7BV8NNYzePh97UmJodJ"


async def _wallet(session, merchant):  # noqa: ANN001, ANN202
    return await add_wallet(
        session, merchant, network="tron", asset_symbol="USDT", address=USDT_CONTRACT
    )


async def _invoice(session, merchant, wallet, *, amount: str = "10"):  # noqa: ANN001, ANN202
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


async def _transfer(
    session,  # noqa: ANN001
    invoice: Invoice,
    wallet,  # noqa: ANN001
    *,
    amount_raw: int = 10_000_000,
    tx_hash: str = "ab" * 32,
    status: TransactionStatus = TransactionStatus.CONFIRMED,
    confirmations: int = 19,
) -> Transaction:
    transfer = Transaction(
        invoice_id=invoice.id,
        wallet_id=wallet.id,
        network=invoice.network,
        tx_hash=tx_hash,
        log_index=0,
        block_number=1,
        from_address=PAYER,
        to_address=wallet.address_norm,
        contract=invoice.contract,
        amount_raw=amount_raw,
        confirmations=confirmations,
        status=status,
    )
    session.add(transfer)
    await session.flush()
    return transfer


class TestList:
    async def test_empty_list_says_so(self, session, merchant) -> None:
        callback = FakeCallbackQuery(data="menu:payments", message=FakeMessage())

        await handler.show_payments(callback, session, merchant)

        assert "Платежей пока нет" in callback.message.last_edit.text

    async def test_paid_invoice_is_listed_with_its_number(self, session, merchant) -> None:
        wallet = await _wallet(session, merchant)
        invoice = await _invoice(session, merchant, wallet)
        await _transfer(session, invoice, wallet)

        callback = FakeCallbackQuery(data="menu:payments", message=FakeMessage())
        await handler.show_payments(callback, session, merchant)

        text = callback.message.last_edit.text
        assert invoice.public_id in text
        assert "10.000000 USDT" in text

    async def test_pending_transfer_is_marked_not_hidden(self, session, merchant) -> None:
        """«Пришёл, но подтверждается» — это другой ответ покупателю."""
        wallet = await _wallet(session, merchant)
        invoice = await _invoice(session, merchant, wallet)
        await _transfer(
            session, invoice, wallet, status=TransactionStatus.CONFIRMING, confirmations=3
        )

        callback = FakeCallbackQuery(data="menu:payments", message=FakeMessage())
        await handler.show_payments(callback, session, merchant)

        assert "🔄" in callback.message.last_edit.text

    async def test_reorged_transfer_is_warned_about(self, session, merchant) -> None:
        """Платёж, исчезнувший из цепи, обязан быть заметен."""
        wallet = await _wallet(session, merchant)
        invoice = await _invoice(session, merchant, wallet)
        await _transfer(session, invoice, wallet, status=TransactionStatus.REORGED)

        callback = FakeCallbackQuery(data="menu:payments", message=FakeMessage())
        await handler.show_payments(callback, session, merchant)

        text = callback.message.last_edit.text
        assert "⚠️" in text
        assert "реорг" in text

    async def test_pagination_walks_pages(self, session, merchant) -> None:
        wallet = await _wallet(session, merchant)
        for index in range(handler.PER_PAGE + 2):
            invoice = await _invoice(session, merchant, wallet)
            await _transfer(session, invoice, wallet, tx_hash=f"{index:02x}" * 32)

        assert await payments_count(session, merchant) == handler.PER_PAGE + 2

        first = FakeCallbackQuery(data="menu:payments", message=FakeMessage())
        await handler.show_payments(first, session, merchant)
        assert f"страница 1 из 2" in first.message.last_edit.text

        second = FakeCallbackQuery(data="pay:list:1", message=FakeMessage())
        await handler.show_page(second, session, merchant)
        assert "страница 2 из 2" in second.message.last_edit.text

    async def test_page_beyond_the_end_is_clamped(self, session, merchant) -> None:
        """Кнопка со старым номером страницы не должна показывать пустоту."""
        wallet = await _wallet(session, merchant)
        invoice = await _invoice(session, merchant, wallet)
        await _transfer(session, invoice, wallet)

        callback = FakeCallbackQuery(data="pay:list:99", message=FakeMessage())
        await handler.show_page(callback, session, merchant)

        assert "страница 1 из 1" in callback.message.last_edit.text

    async def test_only_own_payments_are_counted(self, session, merchant) -> None:
        """В списке не должно быть платежей другого мерчанта."""
        other = Merchant(telegram_id=999_111, title="Чужой")
        session.add(other)
        await session.flush()
        other_wallet = await _wallet(session, other)
        other_invoice = await _invoice(session, other, other_wallet)
        await _transfer(session, other_invoice, other_wallet)

        assert await payments_count(session, merchant) == 0
        assert await recent_payments(session, merchant) == []


class TestCard:
    async def test_card_shows_amount_address_and_hint(self, session, merchant) -> None:
        wallet = await _wallet(session, merchant)
        invoice = await _invoice(session, merchant, wallet)

        callback = FakeCallbackQuery(
            data=f"pay:card:{invoice.id}", message=FakeMessage()
        )
        await handler.show_card(callback, session, merchant)

        text = callback.message.last_edit.text
        assert invoice.public_id in text
        # Сумма со «хвостом» уникальности — ровно та, которую должен отправить
        # покупатель, а не круговая базовая.
        assert texts.money(invoice.amount_raw, invoice.decimals) in text
        assert wallet.address_norm in text
        assert "ждём оплату" in text

    async def test_card_shows_exact_amount_with_tail(self, session, merchant) -> None:
        """Мерчант пересылает покупателю ТУ ЖЕ сумму, что требует система."""
        wallet = await _wallet(session, merchant)
        invoice = await _invoice(session, merchant, wallet)
        expected = texts.money(invoice.amount_raw, invoice.decimals)

        card = await invoice_card(session, merchant, invoice_id=invoice.id)

        assert expected in texts.invoice_card_text(card)
        assert invoice.amount_raw % 10**6 != 0, "хвост уникальности потерялся"

    async def test_card_shows_confirmations_while_confirming(self, session, merchant) -> None:
        wallet = await _wallet(session, merchant)
        invoice = await _invoice(session, merchant, wallet)
        invoice.status = InvoiceStatus.CONFIRMING
        await _transfer(
            session, invoice, wallet, status=TransactionStatus.CONFIRMING, confirmations=7
        )

        card = await invoice_card(session, merchant, invoice_id=invoice.id)

        assert "7" in texts.invoice_card_text(card)

    async def test_card_does_not_contradict_itself(self, session, merchant) -> None:
        """Перевод виден, а состояние ещё «ожидает оплаты» — это надо сказать.

        Такое случается, когда состояние счёта отстало от цепи. Карточка,
        которая молчит об уже найденном переводе, выглядит как ошибка.
        """
        wallet = await _wallet(session, merchant)
        invoice = await _invoice(session, merchant, wallet)
        await _transfer(
            session, invoice, wallet, status=TransactionStatus.DETECTED, confirmations=0
        )

        card = await invoice_card(session, merchant, invoice_id=invoice.id)

        assert "Найден перевод" in texts.invoice_card_text(card)

    async def test_card_shows_remaining_time(self, session, merchant) -> None:
        wallet = await _wallet(session, merchant)
        invoice = await _invoice(session, merchant, wallet)

        card = await invoice_card(session, merchant, invoice_id=invoice.id)
        text = texts.invoice_card_text(card, now=invoice.expires_at - timedelta(minutes=5))

        assert "5 мин" in text

    async def test_expired_invoice_tells_what_to_do(self, session, merchant) -> None:
        wallet = await _wallet(session, merchant)
        invoice = await _invoice(session, merchant, wallet)
        invoice.status = InvoiceStatus.EXPIRED

        card = await invoice_card(session, merchant, invoice_id=invoice.id)

        assert "создайте новый счёт" in texts.invoice_card_text(card)

    async def test_card_is_built_even_without_a_wallet(self, session, merchant) -> None:
        """Кошелёк мог быть удалён — карточка обязана открыться всё равно."""
        wallet = await _wallet(session, merchant)
        invoice = await _invoice(session, merchant, wallet)
        await session.delete(wallet)
        await session.flush()

        card = await invoice_card(session, merchant, invoice_id=invoice.id)

        assert texts.money(invoice.amount_raw, invoice.decimals) in texts.invoice_card_text(card)


class TestAccess:
    async def test_another_merchants_invoice_is_not_opened(self, session, merchant) -> None:
        """Ключевое свойство: чужой счёт не открывается ни по номеру, ни по id.

        Здесь лежат адреса кошельков и суммы. Ошибка в фильтре показала бы их
        постороннему, который просто угадал номер.
        """
        other = Merchant(telegram_id=999_222, title="Чужой")
        session.add(other)
        await session.flush()
        other_wallet = await _wallet(session, other)
        other_invoice = await _invoice(session, other, other_wallet)

        with pytest.raises(MerchantError, match="не найден"):
            await invoice_card(session, merchant, invoice_id=other_invoice.id)
        with pytest.raises(MerchantError, match="не найден"):
            await invoice_card_by_public_id(
                session, merchant, other_invoice.public_id
            )

    async def test_handler_refuses_another_merchants_invoice(self, session, merchant) -> None:
        """Отказ доходит до экрана, а не превращается в пустую карточку."""
        other = Merchant(telegram_id=999_333, title="Чужой")
        session.add(other)
        await session.flush()
        other_wallet = await _wallet(session, other)
        other_invoice = await _invoice(session, other, other_wallet)
        callback = FakeCallbackQuery(
            data=f"pay:card:{other_invoice.id}", message=FakeMessage()
        )

        await handler.show_card(callback, session, merchant)

        assert callback.message.edits == [], "чужой счёт всё-таки показан"
        assert "не найден" in callback.last_answer[0]


class TestSearch:
    async def test_search_finds_invoice_by_number(self, session, merchant) -> None:
        wallet = await _wallet(session, merchant)
        invoice = await _invoice(session, merchant, wallet)
        state = FakeState()
        callback = FakeCallbackQuery(data="pay:find", message=FakeMessage())
        await handler.ask_number(callback, state, merchant)
        prompt_id = callback.message.message_id
        message = FakeMessage(text=invoice.public_id, message_id=200)

        await handler.receive_number(message, state, session, merchant)

        assert invoice.public_id in message.last_sent.text
        assert state.clear_calls == 1
        # Приглашение «пришлите номер» было экраном: оно обязано уйти,
        # иначе рядом с найденным счётом висит просьба его найти.
        assert (message.chat.id, prompt_id) in message.bot.deleted

    async def test_unknown_number_keeps_search_open(self, session, merchant) -> None:
        """Опечатка не должна заставлять начинать поиск заново."""
        state = FakeState()
        message = FakeMessage(text="нет-такого-счёта")

        await handler.receive_number(message, state, session, merchant)

        assert "не найден" in message.last_sent.text
        assert state.clear_calls == 0

    async def test_search_does_not_leak_another_merchants_invoice(
        self, session, merchant
    ) -> None:
        other = Merchant(telegram_id=999_444, title="Чужой")
        session.add(other)
        await session.flush()
        other_wallet = await _wallet(session, other)
        other_invoice = await _invoice(session, other, other_wallet)
        message = FakeMessage(text=other_invoice.public_id)

        await handler.receive_number(message, FakeState(), session, merchant)

        assert "не найден" in message.last_sent.text

    async def test_search_prompt_sets_the_state(self, session, merchant) -> None:
        state = FakeState()
        callback = FakeCallbackQuery(data="pay:find", message=FakeMessage())

        await handler.ask_number(callback, state, merchant)

        assert state.state == InvoiceForm.search
        assert "Поиск счёта" in callback.message.last_edit.text


class TestDemoPayment:
    """Тестовый платёж: путь «подключился → увидел платёж» целиком."""

    async def test_without_a_wallet_it_says_what_to_do(self, session, merchant) -> None:
        callback = FakeCallbackQuery(data="menu:demo", message=FakeMessage())

        await handler.start_demo(callback, session, merchant, Settings(secret_key=""))

        assert "Добавьте кошелёк" in callback.message.last_edit.text

    async def test_creates_a_real_invoice_at_the_merchants_own_address(
        self, session, merchant
    ) -> None:
        """Счёт настоящий: его видно в базе, а не только на экране."""
        wallet = await _wallet(session, merchant)
        callback = FakeCallbackQuery(data="menu:demo", message=FakeMessage())

        await handler.start_demo(callback, session, merchant, Settings(secret_key=""))

        invoice = await session.scalar(
            select(Invoice).where(Invoice.merchant_id == merchant.id)
        )
        assert invoice is not None, "счёт не создан"
        assert invoice.wallet_id == wallet.id
        text = callback.message.last_edit.text
        assert wallet.address_norm in text, "адрес не показан — платить некуда"
        assert texts.money(invoice.amount_raw, invoice.decimals) in text

    async def test_check_before_payment_does_not_claim_success(
        self, session, merchant
    ) -> None:
        wallet = await _wallet(session, merchant)
        invoice = await _invoice(session, merchant, wallet)
        callback = FakeCallbackQuery(
            data=f"demo:check:{invoice.id}", message=FakeMessage()
        )

        await handler.check_demo(callback, session, merchant)

        assert "прошёл весь путь" not in callback.message.last_edit.text
        assert "не оплачен" in callback.last_answer[0]

    async def test_check_after_payment_confirms_the_whole_path(
        self, session, merchant
    ) -> None:
        wallet = await _wallet(session, merchant)
        invoice = await _invoice(session, merchant, wallet)
        invoice.status = InvoiceStatus.PAID
        await session.flush()
        callback = FakeCallbackQuery(
            data=f"demo:check:{invoice.id}", message=FakeMessage()
        )

        await handler.check_demo(callback, session, merchant)

        assert "прошёл весь путь" in callback.message.last_edit.text

    async def test_demo_invoice_belongs_to_the_merchant(self, session, merchant) -> None:
        """Чужой счёт по кнопке «Проверить» тоже не должен открываться."""
        other = Merchant(telegram_id=999_555, title="Чужой")
        session.add(other)
        await session.flush()
        other_wallet = await _wallet(session, other)
        other_invoice = await _invoice(session, other, other_wallet)
        callback = FakeCallbackQuery(
            data=f"demo:check:{other_invoice.id}", message=FakeMessage()
        )

        await handler.check_demo(callback, session, merchant)

        assert callback.message.edits == []
        assert "не найден" in callback.last_answer[0]


class TestCancel:
    """Отмена счёта в боте: карточка, подтверждение и освобождение суммы."""

    async def test_pending_card_offers_cancel(self, session, merchant) -> None:
        wallet = await _wallet(session, merchant)
        invoice = await _invoice(session, merchant, wallet)

        callback = FakeCallbackQuery(data=f"pay:card:{invoice.id}", message=FakeMessage())
        await handler.show_card(callback, session, merchant)

        assert f"pay:cancel_ask:{invoice.id}" in callback_data_of(
            callback.message.last_edit.markup
        )

    async def test_paid_card_hides_cancel(self, session, merchant) -> None:
        """У оплаченного счёта кнопки отмены нет: она вела бы в отказ."""
        wallet = await _wallet(session, merchant)
        invoice = await _invoice(session, merchant, wallet)
        invoice.status = InvoiceStatus.PAID
        await session.flush()

        callback = FakeCallbackQuery(data=f"pay:card:{invoice.id}", message=FakeMessage())
        await handler.show_card(callback, session, merchant)

        markup = str(callback.message.last_edit.markup)
        assert "pay:cancel" not in markup

    async def test_confirm_screen_names_the_consequences(self, session, merchant) -> None:
        """В подтверждении написано «что произойдёт», а не «вы уверены?»."""
        wallet = await _wallet(session, merchant)
        invoice = await _invoice(session, merchant, wallet)

        callback = FakeCallbackQuery(
            data=f"pay:cancel_ask:{invoice.id}", message=FakeMessage()
        )
        await handler.ask_cancel(callback, session, merchant)

        text = callback.message.last_edit.text
        assert f"pay:cancel:{invoice.id}" in callback_data_of(
            callback.message.last_edit.markup
        )
        assert "вернётся в оборот" in text
        assert "Несопоставленные" in text, "не сказано, куда попадёт уже отправленный перевод"

    async def test_cancel_frees_the_amount(self, session, merchant) -> None:
        from invora.services.invoices import active_amounts

        wallet = await _wallet(session, merchant)
        invoice = await _invoice(session, merchant, wallet)
        taken = invoice.amount_raw

        callback = FakeCallbackQuery(
            data=f"pay:cancel:{invoice.id}", message=FakeMessage()
        )
        await handler.cancel_card(callback, session, merchant)

        assert invoice.status is InvoiceStatus.CANCELLED
        assert taken not in await active_amounts(session, wallet.id), (
            "сумма осталась занятой — счёт с тем же хвостом не выставить"
        )
        assert "отменён" in callback.message.last_edit.text

    async def test_cancel_refuses_when_money_arrived(self, session, merchant) -> None:
        """У счёта с пришедшими деньгами отмена разорвала бы связь с платежом."""
        wallet = await _wallet(session, merchant)
        invoice = await _invoice(session, merchant, wallet)
        invoice.status = InvoiceStatus.CONFIRMING
        invoice.received_raw = invoice.amount_raw
        await session.flush()

        callback = FakeCallbackQuery(
            data=f"pay:cancel:{invoice.id}", message=FakeMessage()
        )
        await handler.cancel_card(callback, session, merchant)

        assert invoice.status is InvoiceStatus.CONFIRMING
        assert callback.last_answer[0], "бот промолчал вместо объяснения"


class TestManualInvoice:
    """Счёт из меню: сеть, сумма, настоящий счёт и предел ручных счетов.

    Зачем этот путь вообще есть: пока интеграция не написана, проверить сеть
    можно только руками. Счёт при этом настоящий — тот же путь, что у клиента.
    """

    async def test_without_wallets_it_says_what_to_do(self, session, merchant) -> None:
        callback = FakeCallbackQuery(data="menu:new_invoice", message=FakeMessage())

        await handler.new_invoice(callback, session, merchant, FakeState(), Settings(secret_key=""))

        assert "Добавьте кошелёк" in callback.message.last_edit.text
        assert "wallet:add" in callback_data_of(callback.message.last_edit.markup)

    async def test_several_wallets_asks_the_network(self, session, merchant) -> None:
        await _wallet(session, merchant)
        await add_wallet(
            session,
            merchant,
            network="bsc",
            asset_symbol="USDT",
            address="0x" + "22" * 20,
        )
        callback = FakeCallbackQuery(data="menu:new_invoice", message=FakeMessage())

        await handler.new_invoice(callback, session, merchant, FakeState(), Settings(secret_key=""))

        markup = callback_data_of(callback.message.last_edit.markup)
        assert sum(1 for value in markup if value.startswith("inv:net:")) == 2

    async def test_amount_becomes_a_real_invoice(self, session, merchant) -> None:
        """Счёт настоящий: он идёт тем же путём, что счёт из API."""
        wallet = await _wallet(session, merchant)
        state = FakeState()
        callback = FakeCallbackQuery(data="menu:new_invoice", message=FakeMessage())
        await handler.new_invoice(callback, session, merchant, state, Settings(secret_key=""))
        prompt_id = callback.message.message_id
        message = FakeMessage(text="1,5", message_id=200)

        await handler.create_manual_invoice(message, state, session, merchant, Settings(secret_key=""))

        invoice = (await session.execute(select(Invoice))).scalars().one()
        assert invoice.wallet_id == wallet.id
        assert invoice.amount_base_raw == to_raw(Decimal("1.5"), 6)
        assert invoice.source == INVOICE_SOURCE_BOT
        # Дальше — обычная карточка: тем же экраном пользуется клиентский платёж.
        assert "Счёт" in message.last_sent.text
        assert f"pay:cancel_ask:{invoice.id}" in callback_data_of(message.last_sent.markup)
        # Экран «пришлите сумму» убирается: он предлагал уже сделанное.
        assert (message.chat.id, prompt_id) in message.bot.deleted

    async def test_bad_amount_keeps_the_dialog_open(self, session, merchant) -> None:
        """Опечатка в сумме не должна заставлять начинать заново."""
        await _wallet(session, merchant)
        state = FakeState()
        callback = FakeCallbackQuery(data="menu:new_invoice", message=FakeMessage())
        await handler.new_invoice(callback, session, merchant, state, Settings(secret_key=""))
        message = FakeMessage(text="полтора")

        await handler.create_manual_invoice(message, state, session, merchant, Settings(secret_key=""))

        assert "например" in message.last_sent.text
        assert state.state is not None, "состояние сброшено из-за опечатки"
        assert (await session.execute(select(Invoice))).scalars().all() == []

    async def test_limit_stops_the_extra_invoice(self, session, merchant) -> None:
        """Одиннадцатый ручной счёт не выставляется, и причина названа."""
        wallet = await _wallet(session, merchant)
        for _ in range(10):
            await create_invoice(
                session,
                merchant=merchant,
                wallet=wallet,
                asset=USDT,
                amount_base_raw=to_raw(Decimal("10"), 6),
                confirmations_required=19,
                ttl_seconds=1800,
                tolerance_bps=100,
                source=INVOICE_SOURCE_BOT,
            )
        await session.flush()
        callback = FakeCallbackQuery(data="menu:new_invoice", message=FakeMessage())

        await handler.new_invoice(callback, session, merchant, FakeState(), Settings(secret_key=""))

        text = callback.message.last_edit.text
        assert "больше нет" in text
        assert "не ограничены" in text, "не сказано, что API работает как обычно"
        # И через ввод суммы тоже не создаётся: проверка стоит и там.
        state = FakeState(data={"invoice_wallet_id": wallet.id})
        message = FakeMessage(text="1")
        await handler.create_manual_invoice(message, state, session, merchant, Settings(secret_key=""))
        assert len((await session.execute(select(Invoice))).scalars().all()) == 10

    async def test_limit_counts_only_manual_invoices(self, session, merchant) -> None:
        """Тестовые счета и счета из API предел не расходуют."""
        wallet = await _wallet(session, merchant)
        for source in (INVOICE_SOURCE_BOT_TEST, INVOICE_SOURCE_API, None):
            await create_invoice(
                session,
                merchant=merchant,
                wallet=wallet,
                asset=USDT,
                amount_base_raw=to_raw(Decimal("10"), 6),
                confirmations_required=19,
                ttl_seconds=1800,
                tolerance_bps=100,
                source=source,
            )
        await session.flush()

        assert await manual_invoices_count(session, merchant.id) == 0

    async def test_zero_limit_means_no_limit(self, session, merchant) -> None:
        """Ноль в настройке — «без ограничения»: владелец снимает предел сам."""
        wallet = await _wallet(session, merchant)
        for _ in range(11):
            await create_invoice(
                session,
                merchant=merchant,
                wallet=wallet,
                asset=USDT,
                amount_base_raw=to_raw(Decimal("10"), 6),
                confirmations_required=19,
                ttl_seconds=1800,
                tolerance_bps=100,
                source=INVOICE_SOURCE_BOT,
            )
        await session.flush()
        settings = Settings(secret_key="", manual_invoice_limit=0)
        callback = FakeCallbackQuery(data="menu:new_invoice", message=FakeMessage())

        await handler.new_invoice(callback, session, merchant, FakeState(), settings)

        assert "Осталось ручных счетов" in callback.message.last_edit.text


class TestCodeSample:
    async def test_sample_has_both_variants_and_the_real_base_url(self) -> None:
        """Пример без пропусков: угадывание формата и есть причина бросить."""
        callback = FakeCallbackQuery(data="help:code", message=FakeMessage())
        settings = Settings(secret_key="", public_base_url="https://api.invora.example")

        await handler.show_code(callback, settings)

        text = callback.message.last_edit.text
        assert "https://api.invora.example/v1/invoices" in text
        assert "curl" in text
        assert "httpx" in text, "нет примера для бота"
        assert "X-Invora-Signature" in text
        assert "здесь ваш код" not in text.lower()
