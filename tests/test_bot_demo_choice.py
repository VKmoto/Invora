"""Тестовый платёж: выбор сети и запрет на чужой кошелёк.

Два свойства, которые легко потерять при следующей правке:
  * при нескольких кошельках счёт НЕ выставляется до выбора сети — иначе
    мерчант платит не туда, куда собирался;
  * кошелёк ищется только среди своих. Идентификатор приходит из кнопки,
    то есть может быть любым, и подстановка чужого означала бы счёт на чужой
    адрес — это утечка, а не косметика.
"""

from __future__ import annotations

from sqlalchemy import select

from invora.bot.handlers import payments
from invora.db.models import Invoice, Merchant, Plan
from invora.services.merchants import add_wallet
from tests.bot_fakes import FakeCallbackQuery, FakeState

BSC_ADDRESS = "0x" + "22" * 20
TON_ADDRESS = "0:" + "ab" * 32
TRON_ADDRESS = "TR7NHqjeKQxGTCi8q8ZY4pL8otSzgjLj6t"


async def two_wallets(session, merchant):  # noqa: ANN001
    """По одному кошельку в двух сетях: Tron первым, TON вторым.

    Порядок важен: именно из-за него тест раньше молча уходил в Tron.
    """
    first = await add_wallet(
        session, merchant, network="bsc", asset_symbol="USDT", address=BSC_ADDRESS
    )
    second = await add_wallet(
        session, merchant, network="ton", asset_symbol="USDT", address=TON_ADDRESS
    )
    await session.flush()
    return first, second


async def invoices_of(session) -> list[Invoice]:
    return list((await session.execute(select(Invoice))).scalars().all())


class TestDemoChoice:
    async def test_several_wallets_ask_which_network(self, session, merchant) -> None:
        await two_wallets(session, merchant)
        callback = FakeCallbackQuery(data="menu:demo")

        await payments.start_demo(callback, session, merchant, FakeState())

        assert "какой сети" in callback.message.edits[-1].text
        assert await invoices_of(session) == [], "счёт выставлен до выбора сети"

    async def test_chosen_wallet_gets_the_invoice(self, session, merchant) -> None:
        _first, second = await two_wallets(session, merchant)
        callback = FakeCallbackQuery(data=f"demo:wallet:{second.id}")

        await payments.choose_demo_wallet(callback, session, merchant)

        invoices = await invoices_of(session)
        assert len(invoices) == 1, "счёт должен быть ровно один"
        assert invoices[0].wallet_id == second.id, "счёт выставлен не на тот кошелёк"
        assert "TON" in callback.message.edits[-1].text, "сеть не названа"

    async def test_foreign_wallet_is_refused(self, session, merchant) -> None:
        await two_wallets(session, merchant)
        other = Merchant(telegram_id=999_123, title="Чужой", plan=Plan.FREE)
        session.add(other)
        await session.flush()
        foreign = await add_wallet(
            session,
            other,
            network="tron",
            asset_symbol="USDT",
            address=TRON_ADDRESS,
        )
        await session.flush()

        callback = FakeCallbackQuery(data=f"demo:wallet:{foreign.id}")
        await payments.choose_demo_wallet(callback, session, merchant)

        assert await invoices_of(session) == [], "выставлен счёт на чужой кошелёк"
        assert "не найден" in (callback.last_answer[0] or "")

    async def test_broken_identifier_is_refused(self, session, merchant) -> None:
        """Мусор в callback-данных не должен доходить до базы."""
        await two_wallets(session, merchant)
        callback = FakeCallbackQuery(data="demo:wallet:не-число")

        await payments.choose_demo_wallet(callback, session, merchant)

        assert await invoices_of(session) == []
