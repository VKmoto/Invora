"""Начисление пакета из пульта: сумма берётся из тарифа, а не из воздуха.

ЗАЧЕМ. Кнопка «Начислить пакет» существовала, а обработчика для её callback
не было вовсе: нажатие крутило индикатор и не делало ничего. Нашли это
на живом использовании, а не тестом, — и это отдельный урок: наш сторож
«у каждой кнопки есть обработчик» сравнивает кнопки со СПИСКОМ, который
ведётся руками, поэтому отсутствие обработчика он не ловит.

Здесь проверяется то, что дороже всего: начисляется ровно цена пакета
из тарифа, и действие попадает в журнал пульта.
"""

from __future__ import annotations

from sqlalchemy import select

from invora.bot.handlers import admin
from invora.core.tariffs import format_amount, packages
from invora.db.models import (
    AuditLog,
    LedgerEntry,
    Merchant,
    MerchantStatus,
    Plan,
)
from tests.bot_fakes import FakeCallbackQuery


async def seed(session):  # noqa: ANN001
    merchant = Merchant(
        telegram_id=424_242,
        title="Плательщик",
        plan=Plan.FREE,
        status=MerchantStatus.ACTIVE,
    )
    session.add(merchant)
    await session.flush()
    return merchant


async def ledger(session) -> list[LedgerEntry]:
    return list((await session.execute(select(LedgerEntry))).scalars().all())


class TestCreditPackage:
    async def test_first_step_offers_every_package(self, session) -> None:
        """Первый шаг — выбор пакета: иначе сумму пришлось бы угадывать.

        Пакеты предлагаются КНОПКАМИ: в тексте их нет и быть не должно —
        нажатие и есть выбор. Поэтому проверяются подписи кнопок: там и
        название, и число инвойсов, и цена из тарифа.
        """
        merchant = await seed(session)
        callback = FakeCallbackQuery(data=f"admin:credit:{merchant.id}")

        await admin.credit_package(callback, session, True)

        buttons = str(callback.message.edits[-1].markup)
        for package in packages():
            assert package.title in buttons, f"пакет {package.title} не предложен"
            assert format_amount(package.price_minor) in buttons, (
                f"у пакета {package.title} не показана цена"
            )
        assert await ledger(session) == [], "начислено до выбора пакета"

    async def test_amount_is_taken_from_the_tariff(self, session) -> None:
        """Начисляется цена пакета, а не введённое человеком число."""
        merchant = await seed(session)
        package = packages()[1]

        callback = FakeCallbackQuery(
            data=f"admin:credit:{merchant.id}:{package.id}", user_id=777
        )
        await admin.credit_package(callback, session, True)

        entries = await ledger(session)
        assert len(entries) == 1
        assert entries[0].amount_minor == package.price_minor
        assert package.title in entries[0].description

    async def test_action_is_written_to_the_journal(self, session) -> None:
        """Действие без записи в журнал потом не по чему разбирать."""
        merchant = await seed(session)
        package = packages()[0]

        callback = FakeCallbackQuery(
            data=f"admin:credit:{merchant.id}:{package.id}", user_id=777
        )
        await admin.credit_package(callback, session, True)

        actions = list((await session.execute(select(AuditLog))).scalars().all())
        assert any("credit" in item.action for item in actions), actions

    async def test_outsider_credits_nothing(self, session) -> None:
        """Не владелец сервиса не должен начислять себе баланс."""
        merchant = await seed(session)
        callback = FakeCallbackQuery(data=f"admin:credit:{merchant.id}:start")

        await admin.credit_package(callback, session, False)

        assert await ledger(session) == []

    async def test_unknown_package_is_refused(self, session) -> None:
        """Кнопка со старым пакетом не должна начислять что попало."""
        merchant = await seed(session)
        callback = FakeCallbackQuery(
            data=f"admin:credit:{merchant.id}:такого-нет", user_id=777
        )

        await admin.credit_package(callback, session, True)

        assert await ledger(session) == []
