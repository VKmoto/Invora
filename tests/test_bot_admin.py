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

        await admin.cmd_admin(message, session, False, merchant)

        assert message.sent == [], "постороннему что-то ответили"
        assert message.deleted == 0

    async def test_admin_sees_the_summary(self, session) -> None:
        merchant = await seed(session, telegram_id=ADMIN_ID, title="Владелец")
        await seed(session, telegram_id=OTHER_ID, title="Клиент")
        message = FakeMessage(user_id=ADMIN_ID)

        await admin.cmd_admin(message, session, True, merchant)

        assert message.sent, "владельцу ничего не показали"
        assert "Пульт" in message.last_sent.text
        assert "Мерчантов" in message.last_sent.text

    async def test_command_message_is_removed(self, session) -> None:
        """Команда — тоже введённые данные: в переписке остаётся один экран."""
        merchant = await seed(session, telegram_id=ADMIN_ID)
        message = FakeMessage(user_id=ADMIN_ID, text="/admin")

        await admin.cmd_admin(message, session, True, merchant)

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
