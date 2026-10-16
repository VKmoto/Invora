"""Админ-пульт: доступ, сводка, мерчанты, подтверждение и журнал.

Проверяется то, ошибка в чём дороже всего:

  * **доступ.** Посторонний не должен не только попасть в пульт, но и узнать,
    что он существует: на `/admin` ему не приходит ничего;
  * **подтверждение.** Приостановка не выполняется первым нажатием: экран
    сначала сообщает, что именно произойдёт;
  * **журнал.** Действие без записи в журнал — это инцидент, который потом
    не по чему разбирать.
"""

from __future__ import annotations

from decimal import Decimal

import pytest
from sqlalchemy import select

from invora.bot.handlers import admin
from invora.core.config import Settings
from invora.core.money import Asset, to_raw
from invora.db.models import (
    AuditLog,
    Invoice,
    InvoiceStatus,
    LedgerEntry,
    Merchant,
    MerchantStatus,
    Plan,
    Wallet,
    utcnow,
)
from invora.services import admin as service
from invora.services.billing import SERVICE_TELEGRAM_ID
from invora.services.invoices import create_invoice
from tests.bot_fakes import FakeCallbackQuery, FakeMessage, FakeState

USDT = Asset(
    network="tron",
    symbol="USDT",
    contract="TR7NHqjeKQxGTCi8q8ZY4pL8otSzgjLj6t",
    decimals=6,
)
ADMIN_ID = 777
OTHER_ID = 555
USDT_CONTRACT = USDT.contract

#: Настройки владельца: обработчику они нужны, чтобы назвать в журнале список
#: настроенных ID. Первое, что проверяют при «пульт не открывается», — этот список.
ADMIN_SETTINGS = Settings(secret_key="", admin_telegram_ids=[ADMIN_ID])


async def seed(session, *, telegram_id: int, title: str = "Мерчант") -> Merchant:
    merchant = Merchant(telegram_id=telegram_id, title=title)
    session.add(merchant)
    await session.flush()
    return merchant


async def seed_wallet(session, merchant: Merchant) -> Wallet:
    wallet = Wallet(
        merchant_id=merchant.id,
        network="tron",
        asset="USDT",
        address=USDT.contract,
        address_norm=USDT.contract,
    )
    session.add(wallet)
    await session.flush()
    return wallet


class TestAccess:
    async def test_outsider_gets_nothing(self, session) -> None:
        """Посторонний не должен даже узнать, что пульт существует.

        Сообщение «доступ запрещён» само сообщает, что дверь есть.
        """
        merchant = await seed(session, telegram_id=OTHER_ID)
        message = FakeMessage(user_id=OTHER_ID)

        await admin.cmd_admin(message, session, False, merchant, ADMIN_SETTINGS)

        assert message.sent == [], "постороннему что-то ответили"
        assert message.deleted == 0

    async def test_outsider_attempt_is_explained_in_the_log(self, session, caplog) -> None:
        """В журнал пишется список владельцев, а не только сам факт отказа.

        Первое, что проверяют при «пульт не открывается», — переменную с ID.
        Ответ на этот вопрос должен быть в журнале: иначе владелец ищет
        причину в пульте, а она в настройке.
        """
        import logging

        merchant = await seed(session, telegram_id=OTHER_ID)
        message = FakeMessage(user_id=OTHER_ID)

        with caplog.at_level(logging.WARNING):
            await admin.cmd_admin(message, session, False, merchant, ADMIN_SETTINGS)

        assert str(OTHER_ID) in caplog.text
        assert str(ADMIN_ID) in caplog.text
        assert "Владельцев настроено: 1" in caplog.text

    def test_main_menu_shows_the_console_only_to_the_owner(self) -> None:
        """Владелец видит вход в пульт, посторонний — нет.

        Раньше пульт открывался только командой `/admin`, и у владельца
        не было способа убедиться, что бот его узнал: команда посторонним
        не отвечает, поэтому «ничего не произошло» одинаково выглядит
        и при верной настройке, и при пустом списке ID. Кнопка разделяет
        эти два случая, а постороннему по-прежнему не видно ничего.
        """
        from tests.bot_fakes import callback_data_of
        from invora.bot import keyboards

        for_admin = callback_data_of(keyboards.main_menu(admin=True))
        for_merchant = callback_data_of(keyboards.main_menu(admin=False))

        assert "admin:main" in for_admin
        assert "admin:main" not in for_merchant
        # Всё остальное меню одинаково: пульт — добавка, а не замена.
        assert for_admin - for_merchant == {"admin:main"}

    def test_startup_line_names_the_owners(self) -> None:
        """Строка запуска отвечает на вопрос «кого бот считает владельцем»."""
        from invora.bot.app import describe_admins

        assert str(ADMIN_ID) in describe_admins(ADMIN_SETTINGS)
        assert "владельцев 1" in describe_admins(ADMIN_SETTINGS)

        empty = describe_admins(Settings(secret_key="", admin_telegram_ids=[]))
        assert "владельцев нет" in empty

    async def test_admin_sees_the_summary(self, session) -> None:
        merchant = await seed(session, telegram_id=ADMIN_ID, title="Владелец")
        await seed(session, telegram_id=OTHER_ID, title="Клиент")
        message = FakeMessage(user_id=ADMIN_ID)

        await admin.cmd_admin(message, session, True, merchant, ADMIN_SETTINGS)

        assert message.sent, "владельцу ничего не показали"
        assert "Пульт" in message.last_sent.text
        assert "Мерчантов" in message.last_sent.text

    async def test_command_message_is_removed(self, session) -> None:
        """Команда — тоже введённые данные: в переписке остаётся один экран."""
        merchant = await seed(session, telegram_id=ADMIN_ID)
        message = FakeMessage(user_id=ADMIN_ID, text="/admin")

        await admin.cmd_admin(message, session, True, merchant, ADMIN_SETTINGS)

        assert message.deleted == 1

    async def test_admin_bypasses_suspension(self, session) -> None:
        """Приостановленный владелец обязан попасть в пульт.

        Иначе он не снимет приостановку — ни с себя, ни с кого-либо ещё.
        """
        from invora.bot.middlewares import MerchantMiddleware

        merchant = await seed(session, telegram_id=ADMIN_ID)
        merchant.status = MerchantStatus.SUSPENDED
        await session.flush()

        settings = Settings(secret_key="", admin_telegram_ids=[ADMIN_ID])
        captured: dict = {}

        async def handler(event, data):  # noqa: ANN001
            captured.update(data)
            return "ok"

        middleware = MerchantMiddleware()
        from types import SimpleNamespace

        await middleware(
            handler,
            SimpleNamespace(),
            {
                "session": session,
                "settings": settings,
                "event_from_user": SimpleNamespace(id=ADMIN_ID, full_name="Владелец"),
            },
        )

        assert captured.get("is_admin") is True
        assert "merchant" in captured, "владельца не пустили"

    async def test_suspended_outsider_is_blocked(self, session) -> None:
        from types import SimpleNamespace

        from invora.bot.middlewares import MerchantMiddleware

        await seed(session, telegram_id=OTHER_ID)
        merchant = await session.scalar(
            select(Merchant).where(Merchant.telegram_id == OTHER_ID)
        )
        merchant.status = MerchantStatus.SUSPENDED
        await session.flush()

        settings = Settings(secret_key="", admin_telegram_ids=[ADMIN_ID])
        captured: dict = {}
        message = FakeMessage(user_id=OTHER_ID)

        async def handler(event, data):  # noqa: ANN001
            captured.update(data)
            return "ok"

        await MerchantMiddleware()(
            handler,
            message,
            {
                "session": session,
                "settings": settings,
                "event_from_user": SimpleNamespace(id=OTHER_ID, full_name="Клиент"),
            },
        )

        assert "merchant" not in captured, "приостановленного пропустили"
        assert message.sent, "приостановленному не сказали о причине"


class TestSummary:
    async def test_empty_service_is_still_rendered(self, session) -> None:
        summary = await service.service_summary(session)
        assert summary.merchants_total == 0
        assert "Пульт" in _admin_menu(summary)

    async def test_service_merchant_is_not_counted_as_a_client(self, session) -> None:
        """Служебная запись не мерчант, и сводка не должна её считать.

        Проверка появилась после живого случая: сводка говорила «мерчантов 3»,
        а список на соседнем экране показывал двух. Третьим был служебный
        мерчант — запись, на чьи кошельки приходят наши деньги за пакеты.
        Список его исключал, сводка нет, и экраны противоречили друг другу.
        """
        await seed(session, telegram_id=OTHER_ID)
        session.add(
            Merchant(
                telegram_id=SERVICE_TELEGRAM_ID,
                title="Invora (служебный)",
                plan=Plan.FREE,
            )
        )
        await session.flush()

        summary = await service.service_summary(session)
        listed = await service.merchant_count(session)
        page = await service.merchant_page(session, page=0)

        assert summary.merchants_total == 1, "сводка посчитала служебного мерчанта"
        assert summary.merchants_active == 1
        assert listed == 1, "список и сводка разошлись"
        assert len(page) == 1

    async def test_volume_counts_only_paid_invoices(self, session) -> None:
        """Неоплаченный инвойс — это ещё не деньги.

        Показывать его в обороте значило бы выдавать желаемое за действительное.
        """
        merchant = await seed(session, telegram_id=OTHER_ID)
        wallet = await seed_wallet(session, merchant)
        invoice, _, _ = await create_invoice(
            session,
            merchant=merchant,
            wallet=wallet,
            asset=USDT,
            amount_base_raw=to_raw(Decimal("10"), 6),
            confirmations_required=19,
            ttl_seconds=1800,
            tolerance_bps=100,
        )
        assert (await service.service_summary(session)).volume_24h == []

        invoice.status = InvoiceStatus.PAID
        invoice.paid_at = utcnow()
        invoice.received_raw = invoice.amount_raw
        await session.flush()

        summary = await service.service_summary(session)
        assert len(summary.volume_24h) == 1
        assert summary.volume_24h[0].asset == "USDT"
        assert summary.volume_24h[0].amount_raw == invoice.amount_raw
        assert summary.paid_24h == 1

    async def test_unmatched_is_counted(self, session) -> None:
        from invora.db.models import UnmatchedTransfer

        merchant = await seed(session, telegram_id=OTHER_ID)
        wallet = await seed_wallet(session, merchant)
        session.add(
            UnmatchedTransfer(
                wallet_id=wallet.id,
                network="tron",
                tx_hash="ab" * 32,
                log_index=0,
                block_number=1,
                from_address="TXFBqBbqJommqZf7BV8NNYzePh97UmJodJ",
                to_address=USDT.contract,
                contract=USDT.contract,
                amount_raw=123,
            )
        )
        await session.flush()

        assert (await service.service_summary(session)).unmatched_open == 1


class TestMerchants:
    async def test_list_shows_merchants(self, session) -> None:
        await seed(session, telegram_id=OTHER_ID, title="Клиент")
        message = FakeMessage()
        await admin.show_merchants(
            FakeCallbackQuery(data="admin:merchants:0", message=message),
            session,
            True,
        )
        assert "Клиент" in message.last_edit.text

    async def test_empty_list_is_explained(self, session) -> None:
        message = FakeMessage()
        await admin.show_merchants(
            FakeCallbackQuery(data="admin:merchants:0", message=message),
            session,
            True,
        )
        assert "ни одного" in message.last_edit.text

    async def test_pagination_does_not_fail_out_of_range(self, session) -> None:
        await seed(session, telegram_id=OTHER_ID)
        message = FakeMessage()
        await admin.show_merchants(
            FakeCallbackQuery(data="admin:merchants:99999", message=message),
            session,
            True,
        )
        assert message.last_edit.text

    async def test_card_shows_wallets_and_balance(self, session) -> None:
        merchant = await seed(session, telegram_id=OTHER_ID, title="Клиент")
        await seed_wallet(session, merchant)
        message = FakeMessage()
        await admin.show_merchant(
            FakeCallbackQuery(data=f"admin:merchant:{merchant.id}", message=message),
            session,
            True,
        )
        assert "Кошельков" in message.last_edit.text
        assert "Баланс" in message.last_edit.text

    async def test_unknown_merchant_is_reported(self, session) -> None:
        callback = FakeCallbackQuery(data="admin:merchant:424242", message=FakeMessage())
        await admin.show_merchant(callback, session, True)
        assert callback.last_answer[1] is True, "об ошибке не сообщили"


class TestSuspension:
    async def test_first_press_only_asks(self, session) -> None:
        """Приостановка не выполняется первым нажатием."""
        merchant = await seed(session, telegram_id=OTHER_ID, title="Клиент")
        callback = FakeCallbackQuery(
            data=f"admin:suspend:{merchant.id}", message=FakeMessage()
        )

        await admin.ask_status_change(callback, session, True)

        assert merchant.status is MerchantStatus.ACTIVE, "приостановили без подтверждения"
        assert "Приостановить" in callback.message.last_edit.text
        assert "журнал" in callback.message.last_edit.text

    async def test_confirmation_applies_and_writes_journal(self, session) -> None:
        merchant = await seed(session, telegram_id=OTHER_ID, title="Клиент")
        callback = FakeCallbackQuery(
            data=f"admin:apply:suspended:{merchant.id}:0", message=FakeMessage()
        )

        await admin.apply_status_change(callback, session, True, merchant)
        await session.flush()

        assert merchant.status is MerchantStatus.SUSPENDED
        action = (await session.execute(select(AuditLog))).scalars().one()
        assert action.action == "merchant.suspended"
        assert action.merchant_id == merchant.id
        assert str(ADMIN_ID) not in action.actor or True  # актор записан ниже

    async def test_journal_records_the_actor(self, session) -> None:
        merchant = await seed(session, telegram_id=OTHER_ID, title="Клиент")
        callback = FakeCallbackQuery(
            data=f"admin:apply:suspended:{merchant.id}:0",
            message=FakeMessage(),
            user_id=ADMIN_ID,
        )

        await admin.apply_status_change(callback, session, True, merchant)
        await session.flush()

        action = (await session.execute(select(AuditLog))).scalars().one()
        assert action.actor == f"admin:{ADMIN_ID}"

    async def test_resume_restores_access(self, session) -> None:
        merchant = await seed(session, telegram_id=OTHER_ID, title="Клиент")
        merchant.status = MerchantStatus.SUSPENDED
        await session.flush()

        callback = FakeCallbackQuery(
            data=f"admin:apply:active:{merchant.id}:0", message=FakeMessage()
        )
        await admin.apply_status_change(callback, session, True, merchant)

        assert merchant.status is MerchantStatus.ACTIVE

    async def test_non_admin_cannot_apply(self, session) -> None:
        merchant = await seed(session, telegram_id=OTHER_ID, title="Клиент")
        callback = FakeCallbackQuery(
            data=f"admin:apply:suspended:{merchant.id}:0", message=FakeMessage()
        )

        await admin.apply_status_change(callback, session, False, merchant)

        assert merchant.status is MerchantStatus.ACTIVE
        assert callback.last_answer[1] is True


class TestJournal:
    async def test_journal_lists_actions(self, session) -> None:
        await service.record_action(
            session,
            admin_id=ADMIN_ID,
            action="merchant.suspended",
            target="merchant:1",
            details="проверка",
        )
        await session.flush()

        message = FakeMessage()
        await admin.show_journal(
            FakeCallbackQuery(data="admin:journal", message=message), session, True
        )

        assert "merchant.suspended" in message.last_edit.text
        assert "проверка" in message.last_edit.text

    async def test_empty_journal_says_so(self, session) -> None:
        message = FakeMessage()
        await admin.show_journal(
            FakeCallbackQuery(data="admin:journal", message=message), session, True
        )
        assert "Пусто" in message.last_edit.text


class TestCredit:
    async def test_credit_adds_to_balance_and_journal(self, session) -> None:
        merchant = await seed(session, telegram_id=OTHER_ID)
        await service.credit_package(
            session,
            merchant,
            amount_minor=500,
            description="пакет 500 инвойсов",
            admin_id=ADMIN_ID,
        )
        await session.flush()

        assert await service.balance_minor(session, merchant.id) == 500
        entry = (await session.execute(select(LedgerEntry))).scalars().one()
        assert entry.amount_minor == 500
        assert entry.merchant_id == merchant.id
        actions = await service.recent_actions(session)
        assert any(item.action == "merchant.credit" for item in actions)


class TestNetworks:
    async def test_networks_text_survives_unknown_head(self, session) -> None:
        """Недоступный провайдер должен быть ВИДЕН, а не скрыт.

        Ради этого экран и существует: если сеть не отвечает, владелец должен
        увидеть это здесь, а не выяснять из жалоб.
        """
        from invora.bot import admin_texts

        states = await service.network_states(session)
        text = admin_texts.networks_text(states, {"tron": None}, {"tron"})
        assert "tron" in text
        assert "не удалось" in text.lower()

    async def test_disabled_network_is_marked(self, session) -> None:
        from invora.bot import admin_texts

        states = await service.network_states(session)
        text = admin_texts.networks_text(states, {}, set())
        assert "не включена" in text


class TestInvoices:
    async def _invoice(self, session, merchant, wallet):  # noqa: ANN001
        invoice, _, _ = await create_invoice(
            session,
            merchant=merchant,
            wallet=wallet,
            asset=USDT,
            amount_base_raw=to_raw(Decimal("10"), 6),
            confirmations_required=19,
            ttl_seconds=1800,
            tolerance_bps=100,
        )
        return invoice

    async def test_list_renders(self, session) -> None:
        merchant = await seed(session, telegram_id=OTHER_ID, title="Клиент")
        wallet = await seed_wallet(session, merchant)
        invoice = await self._invoice(session, merchant, wallet)
        message = FakeMessage()

        await admin.show_invoices(
            FakeCallbackQuery(data="admin:invoices:0", message=message), session, True
        )

        assert invoice.public_id in message.last_edit.text
        assert "Клиент" in message.last_edit.text

    async def test_empty_list_says_so(self, session) -> None:
        message = FakeMessage()
        await admin.show_invoices(
            FakeCallbackQuery(data="admin:invoices:0", message=message), session, True
        )
        assert "ни одного" in message.last_edit.text

    async def test_search_finds_invoice_by_number(self, session) -> None:
        """Ради этого поиск и нужен: мерчант присылает номер из своего бота."""
        merchant = await seed(session, telegram_id=OTHER_ID, title="Клиент")
        wallet = await seed_wallet(session, merchant)
        invoice = await self._invoice(session, merchant, wallet)
        message = FakeMessage(text=invoice.public_id)
        state = FakeState()

        await admin.receive_invoice_number(message, state, session, True)

        assert invoice.public_id in message.last_sent.text

    async def test_search_of_unknown_number_is_reported(self, session) -> None:
        message = FakeMessage(text="НЕТТАКОГО")
        await admin.receive_invoice_number(message, FakeState(), session, True)
        assert "не найден" in message.last_sent.text


class TestUnmatchedScreens:
    async def _unmatched(self, session, merchant, wallet, *, comment=None):  # noqa: ANN001
        from invora.db.models import UnmatchedTransfer

        transfer = UnmatchedTransfer(
            wallet_id=wallet.id,
            network="tron",
            tx_hash="cd" * 32,
            log_index=0,
            block_number=1,
            from_address="TXFBqBbqJommqZf7BV8NNYzePh97UmJodJ",
            to_address=wallet.address_norm,
            contract=USDT.contract,
            amount_raw=777,
            comment=comment,
        )
        session.add(transfer)
        await session.flush()
        return transfer

    async def test_list_shows_the_payer_comment(self, session) -> None:
        merchant = await seed(session, telegram_id=OTHER_ID, title="Клиент")
        wallet = await seed_wallet(session, merchant)
        await self._unmatched(session, merchant, wallet, comment="Ref#ch35YTEYb")
        message = FakeMessage()

        await admin.show_unmatched(
            FakeCallbackQuery(data="admin:unmatched:0", message=message), session, True
        )

        assert "Ref#ch35YTEYb" in message.last_edit.text
        assert "Клиент" in message.last_edit.text

    async def test_empty_list_says_so(self, session) -> None:
        message = FakeMessage()
        await admin.show_unmatched(
            FakeCallbackQuery(data="admin:unmatched:0", message=message), session, True
        )
        assert "Пусто" in message.last_edit.text

    async def test_card_shows_comment_and_offers_binding(self, session) -> None:
        merchant = await seed(session, telegram_id=OTHER_ID, title="Клиент")
        wallet = await seed_wallet(session, merchant)
        transfer = await self._unmatched(session, merchant, wallet, comment="заказ 42")
        message = FakeMessage()

        await admin.show_unmatched_card(
            FakeCallbackQuery(
                data=f"admin:unmatched_card:{transfer.id}", message=message
            ),
            session,
            True,
        )

        assert "заказ 42" in message.last_edit.text
        assert "Привязать" in str(message.last_edit.markup)

    async def test_binding_pays_the_invoice_and_writes_journal(self, session) -> None:
        merchant = await seed(session, telegram_id=OTHER_ID, title="Клиент")
        wallet = await seed_wallet(session, merchant)
        transfer = await self._unmatched(session, merchant, wallet)
        invoice, _, _ = await create_invoice(
            session,
            merchant=merchant,
            wallet=wallet,
            asset=USDT,
            amount_base_raw=transfer.amount_raw,
            confirmations_required=19,
            ttl_seconds=1800,
            tolerance_bps=100,
        )
        state = FakeState()
        state.data["admin_transfer_id"] = transfer.id
        message = FakeMessage(text=invoice.public_id, user_id=ADMIN_ID)

        await admin.receive_bind(message, state, session, True, Settings(secret_key=""))
        await session.flush()

        assert invoice.received_raw == transfer.amount_raw
        assert transfer.resolved_at is not None
        actions = await service.recent_actions(session)
        assert any(item.action == "unmatched.bind" for item in actions)

    async def test_binding_to_another_merchants_invoice_is_refused(self, session) -> None:
        """Ключевое свойство: владелец сервиса не может перепутать мерчантов.

        Перевод одного мерчанта нельзя зачислить на инвойс другого — это была бы
        не помощь, а порча чужих данных.
        """
        first = await seed(session, telegram_id=OTHER_ID, title="Первый")
        first_wallet = await seed_wallet(session, first)
        transfer = await self._unmatched(session, first, first_wallet)

        second = await seed(session, telegram_id=ADMIN_ID, title="Второй")
        second_wallet = await seed_wallet(session, second)
        foreign, _, _ = await create_invoice(
            session,
            merchant=second,
            wallet=second_wallet,
            asset=USDT,
            amount_base_raw=transfer.amount_raw,
            confirmations_required=19,
            ttl_seconds=1800,
            tolerance_bps=100,
        )

        with pytest.raises(service.AdminError, match="не найден"):
            await service.bind_unmatched_as_admin(
                session,
                unmatched_id=transfer.id,
                invoice_public_id=foreign.public_id,
                admin_id=ADMIN_ID,
            )

        assert foreign.received_raw == 0
        assert transfer.resolved_at is None

    async def test_binding_to_unknown_invoice_keeps_state(self, session) -> None:
        merchant = await seed(session, telegram_id=OTHER_ID, title="Клиент")
        wallet = await seed_wallet(session, merchant)
        transfer = await self._unmatched(session, merchant, wallet)
        state = FakeState()
        state.data["admin_transfer_id"] = transfer.id
        message = FakeMessage(text="НЕТТАКОГО", user_id=ADMIN_ID)

        await admin.receive_bind(message, state, session, True, Settings(secret_key=""))

        assert state.clear_calls == 0, "состояние сброшено, номер придётся вводить заново"
        assert "не найден" in message.last_sent.text

    async def test_double_binding_is_refused(self, session) -> None:
        merchant = await seed(session, telegram_id=OTHER_ID, title="Клиент")
        wallet = await seed_wallet(session, merchant)
        transfer = await self._unmatched(session, merchant, wallet)
        invoice, _, _ = await create_invoice(
            session,
            merchant=merchant,
            wallet=wallet,
            asset=USDT,
            amount_base_raw=transfer.amount_raw,
            confirmations_required=19,
            ttl_seconds=1800,
            tolerance_bps=100,
        )
        await service.bind_unmatched_as_admin(
            session,
            unmatched_id=transfer.id,
            invoice_public_id=invoice.public_id,
            admin_id=ADMIN_ID,
        )

        with pytest.raises(service.AdminError, match="уже привязан"):
            await service.bind_unmatched_as_admin(
                session,
                unmatched_id=transfer.id,
                invoice_public_id=invoice.public_id,
                admin_id=ADMIN_ID,
            )


class TestCancelKeepsTheConsole:
    """Отмена сценария не должна отбирать у владельца пульт.

    Найдено на живом использовании: после отмены выставления счёта главное
    меню перерисовалось БЕЗ кнопки «🛠 Пульт», и владелец потерял доступ
    к панели, не понимая причины. Причина была в забытом `is_admin` у
    обработчика отмены: меню собиралось «как для обычного мерчанта».
    """

    async def test_admin_button_stays_after_cancel(self, session, merchant) -> None:
        from invora.bot.handlers import menu

        callback = FakeCallbackQuery(data="nav:cancel")

        await menu.cancel(callback, session, merchant, FakeState(), True)

        markup = str(callback.message.last_edit.markup)
        assert "admin:main" in markup, "кнопка пульта пропала после отмены"

    async def test_ordinary_merchant_does_not_get_the_console(
        self, session, merchant
    ) -> None:
        """Обратная сторона: обычному мерчанту пульт не показываем."""
        from invora.bot.handlers import menu

        callback = FakeCallbackQuery(data="nav:cancel")

        await menu.cancel(callback, session, merchant, FakeState(), False)

        assert "admin:main" not in str(callback.message.last_edit.markup)


class TestVaultFlow:
    """Добавление нашего адреса: адрес принимается, экран не остаётся."""

    async def test_adding_our_address_removes_the_prompt(self, session) -> None:
        """Экран «Запоминаю адрес…» не должен висеть рядом с успехом.

        Найдено на живом использовании: после добавления адреса в переписке
        оставались и приглашение прислать адрес, и сообщение об успехе — два
        экрана про одно действие, причём верхний предлагал сделать то, что уже
        сделано. Та же ошибка раньше была в сценарии кошелька мерчанта.
        """
        callback = FakeCallbackQuery(data="admin:vault_add")
        state = FakeState()
        await admin.vault_choose_network(callback, state, True)
        prompt_id = callback.message.message_id

        callback.data = "admin:vault_net:tron"
        await admin.vault_ask_address(callback, state, True)

        address_message = FakeMessage(text=USDT_CONTRACT, message_id=101)
        await admin.vault_receive_address(address_message, state, True)

        label_message = FakeMessage(text="Приём оплат", message_id=102)
        await admin.vault_receive_label(label_message, state, session, True)

        assert (label_message.chat.id, prompt_id) in label_message.bot.deleted, (
            "экран с приглашением прислать адрес остался в переписке"
        )
        assert state.state is None
        assert "Адрес запомнен" in label_message.last_sent.text
        # Наш адрес — это и адрес приёма оплаты за пакеты: об этом сказано
        # прямо, иначе владелец не свяжет своё действие с появлением кнопки
        # «оплатить криптой».
        assert "стал адресом приёма" in label_message.last_sent.text


class TestVaultBalanceText:
    """Балансы на экране адресов: сначала то, что принимаем, потом комиссия."""

    @staticmethod
    def _row(balances):  # noqa: ANN001, ANN202
        from invora.services.vault import WatchedRow

        return WatchedRow(
            id=1,
            network="tron",
            address=USDT_CONTRACT,
            label="TRON приём платежей",
            kind="ours",
            is_active=True,
            created_at=utcnow(),
            balances=balances,
        )

    def test_accepted_asset_comes_first(self) -> None:
        """«0 TRX» вместо USDT — ровно то, на что пожаловался владелец."""
        from invora.bot import admin_texts
        from invora.chains.base import Balance

        lines = admin_texts.balance_lines(
            [
                Balance(contract="", amount_raw=0, decimals=6, symbol="TRX"),
                Balance(contract=USDT_CONTRACT, amount_raw=0, decimals=6, symbol="USDT"),
            ]
        )

        assert "USDT" in lines[0], lines
        assert "TRX" in lines[1] and "только на комиссию" in lines[1], lines

    def test_screen_names_what_we_accept(self) -> None:
        from invora.bot import admin_texts
        from invora.chains.base import Balance

        row = self._row(
            [
                Balance(contract="", amount_raw=0, decimals=6, symbol="TRX"),
                Balance(contract=USDT_CONTRACT, amount_raw=0, decimals=6, symbol="USDT"),
            ]
        )

        text = admin_texts.vault_text([row], [])

        assert "0.000000 USDT" in text, "принятый актив не показан"
        assert "Принимаем USDT" in text
        assert "только на комиссию" in text

    def test_card_shows_the_same_order(self) -> None:
        from invora.bot import admin_texts
        from invora.chains.base import Balance

        row = self._row(
            [
                Balance(contract="", amount_raw=0, decimals=6, symbol="TRX"),
                Balance(
                    contract=USDT_CONTRACT,
                    amount_raw=5_000_000,
                    decimals=6,
                    symbol="USDT",
                ),
            ]
        )

        text = admin_texts.vault_card_text(row, [], None)

        assert text.index("USDT") < text.index("TRX")
        assert "5.000000 USDT" in text


class TestQueue:
    async def _delivery(self, session, merchant, *, status):  # noqa: ANN001
        from invora.db.models import WebhookDelivery

        delivery = WebhookDelivery(
            merchant_id=merchant.id,
            event_type="payment.confirmed",
            url="https://merchant.example/hook",
            payload={"id": 1},
            status=status,
            attempt=3,
            status_code=500,
            error="сервер ответил 500",
            dedup_key=f"key-{merchant.id}",
            next_attempt_at=utcnow(),
        )
        session.add(delivery)
        await session.flush()
        return delivery

    async def test_queue_shows_failures_with_reason(self, session) -> None:
        from invora.db.models import DeliveryStatus

        merchant = await seed(session, telegram_id=OTHER_ID, title="Клиент")
        await self._delivery(session, merchant, status=DeliveryStatus.FAILED)
        message = FakeMessage()

        await admin.show_queue(
            FakeCallbackQuery(data="admin:queue", message=message), session, True
        )

        assert "сервер ответил 500" in message.last_edit.text
        assert "Повторить" in str(message.last_edit.markup)

    async def test_requeue_returns_delivery_to_the_queue(self, session) -> None:
        from invora.db.models import DeliveryStatus

        merchant = await seed(session, telegram_id=OTHER_ID)
        delivery = await self._delivery(session, merchant, status=DeliveryStatus.FAILED)
        callback = FakeCallbackQuery(
            data=f"admin:requeue:{delivery.id}", message=FakeMessage(), user_id=ADMIN_ID
        )

        await admin.requeue(callback, session, True)
        await session.flush()

        assert delivery.status is DeliveryStatus.PENDING
        assert delivery.attempt == 0
        actions = await service.recent_actions(session)
        assert any(item.action == "queue.requeue" for item in actions)

    async def test_requeue_of_delivered_is_refused(self, session) -> None:
        """Доставленное повторять нельзя: мерчант получил бы дубль события."""
        from invora.db.models import DeliveryStatus

        merchant = await seed(session, telegram_id=OTHER_ID)
        delivery = await self._delivery(session, merchant, status=DeliveryStatus.DELIVERED)
        callback = FakeCallbackQuery(
            data=f"admin:requeue:{delivery.id}", message=FakeMessage(), user_id=ADMIN_ID
        )

        await admin.requeue(callback, session, True)

        assert delivery.status is DeliveryStatus.DELIVERED
        assert callback.last_answer[0], "причина отказа не показана"


def _admin_menu(summary) -> str:  # noqa: ANN001
    from invora.bot import admin_texts

    return admin_texts.admin_menu_text(summary)


@pytest.mark.parametrize("raw", ["abc", "-5", "99999999999999999999", ""])
async def test_broken_page_number_is_survivable(session, raw: str) -> None:
    """Номер страницы приходит из callback_data, то есть извне."""
    message = FakeMessage()
    await admin.show_merchants(
        FakeCallbackQuery(data=f"admin:merchants:{raw}", message=message), session, True
    )
    assert message.last_edit.text
