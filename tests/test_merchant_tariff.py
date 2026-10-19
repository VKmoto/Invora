"""Тариф, квота, списание и покупка пакетов.

Проверяется то, из-за чего этот модуль вообще появился: сервис должен уметь
СЧИТАТЬ деньги, а не только принимать их. Три свойства важнее остальных:

  * бесплатные инвойсы не списывают баланс, а платные — списывают;
  * при исчерпанном балансе счёт не создаётся вовсе (а не создаётся «на потом»);
  * пакет не начисляется дважды ни при повторном нажатии, ни при повторной
    доставке платежа от Telegram.
"""

from __future__ import annotations

from datetime import timedelta
from decimal import Decimal
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from invora.bot import texts
from invora.bot.handlers import tariff as handler
from invora.bot.handlers import wallets as wallet_handler
from invora.core.config import Settings
from invora.core.money import Asset, to_raw
from invora.core.tariffs import (
    CURRENCY,
    DECIMALS,
    FREE_INVOICES_PER_MONTH,
    GRACE_DAYS,
    PACKAGE_SPECS,
    find_package,
    format_amount,
    format_price,
    packages,
    price_per_invoice_minor,
    to_minor,
)
from invora.db.models import (
    Invoice,
    InvoiceStatus,
    LedgerEntry,
    LedgerKind,
    Merchant,
    MerchantStatus,
    utcnow,
)
from invora.services import billing
from invora.services.invoices import create_invoice
from invora.services.merchants import add_wallet
from tests.bot_fakes import FakeCallbackQuery, FakeMessage

USDT_CONTRACT = "TR7NHqjeKQxGTCi8q8ZY4pL8otSzgjLj6t"
USDT = Asset(network="tron", symbol="USDT", contract=USDT_CONTRACT, decimals=6)
START = find_package("start")
COMPANY_ADDRESS = "TF2Hxh3wAqWdQrUp4572DapTypv6G9zANf"
#: Адрес для второй сети: у BSC своя форма записи, и адрес Tron там не примут.
BSC_ADDRESS = "0x" + "22" * 20


async def _service_wallet(session, network: str = "tron"):  # noqa: ANN001, ANN202
    """Наш адрес приёма оплаты за пакеты.

    В пульте такой адрес сразу становится кошельком служебного мерчанта —
    из этого же списка берётся, в каких сетях предлагать оплату криптой.
    """
    address = BSC_ADDRESS if network == "bsc" else COMPANY_ADDRESS
    return await billing.ensure_service_wallet(
        session, network=network, address=address
    )


async def _wallet(session, merchant):  # noqa: ANN001, ANN202
    return await add_wallet(
        session, merchant, network="tron", asset_symbol="USDT", address=USDT_CONTRACT
    )


async def _spend_free_quota(session, merchant, wallet, *, count=None):  # noqa: ANN001
    """Израсходовать бесплатные инвойсы месяца."""
    limit = FREE_INVOICES_PER_MONTH if count is None else count
    for _ in range(limit):
        await create_invoice(
            session,
            merchant=merchant,
            wallet=wallet,
            asset=USDT,
            amount_base_raw=to_raw(Decimal("10"), 6),
            confirmations_required=19,
            ttl_seconds=1800,
            tolerance_bps=100,
        )
    await session.flush()


class TestQuota:
    async def test_fresh_merchant_has_the_full_free_quota(self, session, merchant) -> None:
        state = await billing.quota_state(session, merchant)

        assert state.free_limit == FREE_INVOICES_PER_MONTH
        assert state.free_left == FREE_INVOICES_PER_MONTH
        assert state.balance_minor == 0
        assert not state.blocked, "новый мерчант заблокирован без причины"

    async def test_free_invoices_are_not_charged(self, session, merchant) -> None:
        wallet = await _wallet(session, merchant)
        await _spend_free_quota(session, merchant, wallet, count=3)

        state = await billing.quota_state(session, merchant)

        assert state.used_this_month == 3
        assert state.beyond_free == 0
        assert await billing.balance_minor(session, merchant.id) == 0
        charges = (
            await session.execute(
                LedgerEntry.__table__.select().where(
                    LedgerEntry.kind == LedgerKind.CHARGE
                )
            )
        ).all()
        assert charges == [], "за бесплатные инвойсы списали деньги"

    async def test_invoice_beyond_the_quota_charges_the_balance(self, session, merchant) -> None:
        """Сверх лимита счёт стоит денег — и это видно в журнале."""
        wallet = await _wallet(session, merchant)
        await billing.grant_package(
            session, merchant, START, description="проверка"
        )
        await _spend_free_quota(session, merchant, wallet)

        invoice, _allocation, created = await create_invoice(
            session,
            merchant=merchant,
            wallet=wallet,
            asset=USDT,
            amount_base_raw=to_raw(Decimal("10"), 6),
            confirmations_required=19,
            ttl_seconds=1800,
            tolerance_bps=100,
        )
        await session.flush()

        assert created
        assert await billing.balance_minor(session, merchant.id) == (
            START.price_minor - price_per_invoice_minor()
        )
        charge = await session.scalar(
            LedgerEntry.__table__.select().where(LedgerEntry.ref_invoice_id == invoice.id)
        )
        assert charge is not None, "списание не записано"

    async def test_no_balance_blocks_new_invoices(self, session, merchant) -> None:
        """Счёт не создаётся вовсе: занять адрес и сумму впустую нельзя."""
        wallet = await _wallet(session, merchant)
        await _spend_free_quota(session, merchant, wallet)

        with pytest.raises(Exception, match="бесплатные инвойсы исчерпаны"):
            await create_invoice(
                session,
                merchant=merchant,
                wallet=wallet,
                asset=USDT,
                amount_base_raw=to_raw(Decimal("10"), 6),
                confirmations_required=19,
                ttl_seconds=1800,
                tolerance_bps=100,
            )

        state = await billing.quota_state(session, merchant)
        assert state.blocked
        assert state.free_left == 0

    async def test_grace_period_keeps_working_after_the_balance_runs_out(
        self, session, merchant
    ) -> None:
        """Мерчант, который платил и исчерпал, получает время на пополнение."""
        wallet = await _wallet(session, merchant)
        await billing.grant_package(session, merchant, START, description="было")
        await _spend_free_quota(session, merchant, wallet)
        # Тратим весь баланс: списаний ровно на сумму пакета.
        spends = START.price_minor // price_per_invoice_minor()
        for _ in range(spends):
            await create_invoice(
                session,
                merchant=merchant,
                wallet=wallet,
                asset=USDT,
                amount_base_raw=to_raw(Decimal("10"), 6),
                confirmations_required=19,
                ttl_seconds=1800,
                tolerance_bps=100,
            )
        await session.flush()

        state = await billing.quota_state(session, merchant)

        assert state.balance_minor == 0
        assert not state.blocked, "грейс-период не сработал сразу после исчерпания"
        assert state.in_grace
        assert state.grace_until is not None

    async def test_grace_expires(self, session, merchant) -> None:
        """По истечении грейса работа останавливается, и причина названа."""
        wallet = await _wallet(session, merchant)
        await billing.grant_package(session, merchant, START, description="было")
        await _spend_free_quota(session, merchant, wallet)
        spends = START.price_minor // price_per_invoice_minor()
        for _ in range(spends):
            await create_invoice(
                session,
                merchant=merchant,
                wallet=wallet,
                asset=USDT,
                amount_base_raw=to_raw(Decimal("10"), 6),
                confirmations_required=19,
                ttl_seconds=1800,
                tolerance_bps=100,
            )
        await session.flush()

        later = utcnow() + timedelta(days=GRACE_DAYS + 1)
        state = await billing.quota_state(session, merchant, now=later)

        assert state.blocked
        assert "срок пополнения вышел" in (state.reason or "")

    async def test_suspended_merchant_is_blocked_regardless_of_balance(
        self, session, merchant
    ) -> None:
        wallet = await _wallet(session, merchant)
        await billing.grant_package(session, merchant, START, description="есть")
        await _spend_free_quota(session, merchant, wallet)
        merchant.status = MerchantStatus.SUSPENDED

        state = await billing.quota_state(session, merchant)

        assert state.blocked
        assert "приостановлен" in (state.reason or "")

    async def test_service_merchant_is_not_billed(self, session, settings) -> None:
        """Наши собственные счета на пополнение тарифицировать нечем."""
        service = await billing.service_merchant(session, settings)
        assert service.telegram_id == billing.SERVICE_TELEGRAM_ID
        state = await billing.quota_state(session, service)
        assert state.used_this_month == 0


class TestPackages:
    async def test_grant_increases_the_balance(self, session, merchant) -> None:
        await billing.grant_package(session, merchant, START, description="тест")
        await session.flush()

        assert await billing.balance_minor(session, merchant.id) == START.price_minor

    async def test_movements_are_visible(self, session, merchant) -> None:
        await billing.grant_package(session, merchant, START, description="пакет")
        await session.flush()

        movements = await billing.ledger_movements(session, merchant.id)

        assert len(movements) == 1
        assert movements[0].kind is LedgerKind.TOPUP
        assert movements[0].currency == CURRENCY

    def test_catalog_prices_per_invoice_drop(self) -> None:
        """Больший пакет обязан быть выгоднее — иначе его незачем покупать."""
        catalog = packages()
        per_invoice = [item.per_invoice_minor for item in catalog]
        assert per_invoice == sorted(per_invoice, reverse=True)
        assert all(item.price_minor > 0 and item.stars > 0 for item in catalog)

    def test_unknown_package_is_none(self) -> None:
        assert find_package("нет-такого") is None
        assert find_package("") is None


class TestPriceIsComputedFromOneNumber:
    """Цена счёта — одна переменная, пакеты — формула со скидками.

    ЗАЧЕМ ОТДЕЛЬНЫЙ НАБОР. Раньше цены пакетов были вписаны числами и ничего
    не знали о цене за счёт: правка одной цифры оставляла вторую прежней, и обе
    выглядели правильными. Здесь проверяется, что связь есть, что скидки —
    именно те, о которых договорились, и что цена из настроек доходит
    до биллинга, а не остаётся в документации.
    """

    def test_packages_are_the_agreed_discounts(self) -> None:
        """Скидки 0.5 / 0.375 / 0.25 — коммерческое решение, а не деталь."""
        assert [spec.discount for spec in PACKAGE_SPECS] == [
            Decimal("0.5"),
            Decimal("0.375"),
            Decimal("0.25"),
        ]

    def test_default_price_gives_the_published_prices(self) -> None:
        """0.02 USDT за счёт — это 5, 15 и 50 USDT за пакеты."""
        catalog = packages(Decimal("0.02"))

        assert [item.price_minor for item in catalog] == [
            5_000_000,
            15_000_000,
            50_000_000,
        ]
        assert [format_price(item.per_invoice_minor) for item in catalog] == [
            "0.01",
            "0.0075",
            "0.005",
        ]

    def test_price_is_trimmed_but_the_invoice_amount_is_not(self) -> None:
        """Цену объявляют, сумму счёта переводят — правила показа разные.

        Если обрезать нули у суммы счёта, плательщик увидит «10.004271»
        и без хвоста не найдётся; если не обрезать у цены, витрина говорит
        «5.000000 USDT» там, где речь о ровно пяти. Здесь закреплены оба
        правила и то, что они не перепутаны.
        """
        assert format_price(5_000_000) == "5"
        assert format_price(7_500) == "0.0075"
        assert format_price(20_000) == "0.02"
        assert format_amount(5_000_000) == "5.000000"
        # Хвост у суммы — значащие цифры, и они остаются в обоих видах.
        assert format_price(10_004_271) == "10.004271"
        assert format_amount(10_004_271) == "10.004271"

    def test_another_price_moves_every_package(self) -> None:
        """Цена задаётся настройкой — пакеты обязаны ехать вместе с ней."""
        catalog = packages(Decimal("0.03"))

        assert [item.price_minor for item in catalog] == [
            7_500_000,
            22_500_000,
            75_000_000,
        ]

    def test_tiny_price_does_not_make_a_free_package(self) -> None:
        """Цена мельче младшего разряда не должна давать пакет за ноль."""
        catalog = packages(Decimal("0.000001"))

        assert all(item.price_minor >= 1 for item in catalog)

    def test_price_comes_from_settings(self, monkeypatch) -> None:
        """Настроенная цена — это то, что видит и списывает биллинг."""
        from invora.core import tariffs

        monkeypatch.setattr(
            tariffs, "price_per_invoice", lambda: Decimal("0.03")
        )

        assert price_per_invoice_minor() == 30_000
        assert packages()[0].price_minor == 7_500_000
        assert find_package("start").price_minor == 7_500_000
        assert find_package("start", price=Decimal("0.02")).price_minor == 5_000_000

    async def test_quota_state_shows_the_configured_price(
        self, session, merchant, monkeypatch
    ) -> None:
        """Цена на экране мерчанта не должна расходиться с ценой списания."""
        from invora.core import tariffs

        monkeypatch.setattr(
            tariffs, "price_per_invoice", lambda: Decimal("0.03")
        )

        state = await billing.quota_state(session, merchant)

        assert state.price_per_invoice_minor == 30_000

    def test_setting_reads_the_price_from_the_environment(self) -> None:
        """`INVORA_PRICE_PER_INVOICE=0.02` — то, чем цена задаётся на сервере."""
        from invora.core.config import Settings

        assert Settings(price_per_invoice="0.02").price_per_invoice == Decimal("0.02")
        # Запятая — привычная запись числа; она не должна выглядеть опечаткой.
        assert Settings(price_per_invoice="0,03").price_per_invoice == Decimal("0.03")
        # Лишние нули — та же цена, а не повод не запуститься.
        assert Settings(price_per_invoice="0.0200000000").price_per_invoice == Decimal(
            "0.02"
        )
        # Пустая переменная означает «как в коде», а не отказ запуска.
        assert Settings(price_per_invoice="").price_per_invoice == Decimal("0.02")

    def test_impossible_price_refuses_to_start(self) -> None:
        """Ноль или слишком мелкая цена — отказ на старте, а не тихая потеря."""
        from pydantic import ValidationError

        from invora.core.config import Settings

        with pytest.raises(ValidationError):
            Settings(price_per_invoice="0")
        with pytest.raises(ValidationError):
            Settings(price_per_invoice="0.0000001")

    def test_star_prices_cover_the_holding_period(self) -> None:
        """Звёзды дороже крипты на 10–20 %: это плата за холд 21 день.

        Доход на звезду у Telegram фиксированный (порядка $0.013), поэтому
        «дороже» считается в деньгах, а не в числе звёзд. Проверка нужна
        потому, что связь между двумя ценами ниоткуда не видна: правя одну,
        вторую легко забыть — а тогда пакет за звёзды продавался бы дешевле,
        чем за крипту, и ожидание вывода оплачивали бы мы.
        """
        star_usd = Decimal("0.013")
        unit = Decimal(10**DECIMALS)
        for package in packages():
            received = Decimal(package.stars) * star_usd
            price = Decimal(package.price_minor) / unit
            markup = (received - price) / price
            assert Decimal("0.10") <= markup <= Decimal("0.20"), (
                f"{package.title}: надбавка за холд {markup:.1%} вне полосы 10–20 %"
            )

    def test_price_and_packages_agree_with_billing(self) -> None:
        """Цена за счёт в младших единицах — та же арифметика, что и в балансе."""
        assert to_minor(Decimal("0.02")) == 20_000
        assert price_per_invoice_minor(Decimal("0.02")) == 20_000


class TestCryptoTopUp:
    async def test_topup_invoice_uses_our_address_and_names_the_buyer(
        self, session, merchant, settings
    ) -> None:
        await _service_wallet(session)

        invoice, created = await billing.create_topup_invoice(
            session, merchant, START
        )
        await session.flush()

        assert created
        assert invoice.amount_base_raw == START.price_minor
        assert invoice.idempotency_key == billing.topup_key(merchant.id, START.id)
        parsed = await billing.package_from_topup_key(invoice.idempotency_key)
        assert parsed is not None
        assert parsed[0] == merchant.id
        assert parsed[1].id == START.id

    async def test_second_request_returns_the_same_invoice(
        self, session, merchant, settings
    ) -> None:
        """Повторное нажатие не должно создавать второй счёт."""
        await _service_wallet(session)
        first, _ = await billing.create_topup_invoice(session, merchant, START)
        await session.flush()
        second, created = await billing.create_topup_invoice(
            session, merchant, START
        )

        assert not created
        assert second.id == first.id

    async def test_unpaid_invoice_does_not_grant(self, session, merchant, settings) -> None:
        await _service_wallet(session)
        await billing.create_topup_invoice(session, merchant, START)
        await session.flush()

        with pytest.raises(billing.BillingError, match="не подтверждена"):
            await billing.confirm_topup(session, merchant, START)

        assert await billing.balance_minor(session, merchant.id) == 0

    async def test_paid_invoice_grants_exactly_once(self, session, merchant, settings) -> None:
        """Повторная проверка не должна начислять пакет второй раз."""
        await _service_wallet(session)
        invoice, _ = await billing.create_topup_invoice(session, merchant, START)
        invoice.status = InvoiceStatus.PAID
        invoice.received_raw = invoice.amount_raw
        await session.flush()

        await billing.confirm_topup(session, merchant, START)
        await session.flush()
        assert await billing.balance_minor(session, merchant.id) == START.price_minor

        with pytest.raises(billing.BillingError, match="уже начислен"):
            await billing.confirm_topup(session, merchant, START)

        assert await billing.balance_minor(session, merchant.id) == START.price_minor

    async def test_unconfigured_network_is_refused(self, session, merchant, settings) -> None:
        with pytest.raises(billing.BillingError, match="не настроена"):
            await billing.create_topup_invoice(session, merchant, START)

    async def test_underpaid_topup_does_not_grant(self, session, merchant, settings) -> None:
        """Счёт за пакет, закрытый копеечным переводом, пакета не даёт.

        Достаточно одного активного счёта и допуска на недоплату, чтобы счёт
        за 5 USDT закрылся переводом на копейки. Начислить по такому счёту
        полный пакет значило бы подарить его.
        """
        await _service_wallet(session)
        invoice, _ = await billing.create_topup_invoice(session, merchant, START)
        invoice.status = InvoiceStatus.PAID
        invoice.received_raw = 1_000  # копейки против цены пакета
        await session.flush()

        with pytest.raises(billing.BillingError, match="вместо"):
            await billing.confirm_topup(session, merchant, START)

        assert await billing.balance_minor(session, merchant.id) == 0

    async def test_expired_topup_invoice_is_replaced(self, session, merchant, settings) -> None:
        """Истёкший счёт нельзя показывать как действующий.

        Платёж по истёкшему счёту не сопоставится вовсе: такой счёт не входит
        в список активных, и деньги уйдут в несопоставленные. Поэтому на новое
        нажатие выставляется НОВЫЙ счёт.
        """
        await _service_wallet(session)
        first, _ = await billing.create_topup_invoice(session, merchant, START)
        first.status = InvoiceStatus.EXPIRED
        await session.flush()

        second, created = await billing.create_topup_invoice(
            session, merchant, START
        )

        assert second.id != first.id, "вернулся истёкший счёт"
        assert created
        assert second.status is InvoiceStatus.PENDING

    async def test_paid_topup_is_granted_without_the_button(
        self, session, merchant, settings
    ) -> None:
        """Мерчант может закрыть бота — пакет обязан начислиться сам."""
        await _service_wallet(session)
        invoice, _ = await billing.create_topup_invoice(session, merchant, START)
        invoice.status = InvoiceStatus.PAID
        invoice.received_raw = invoice.amount_raw
        await session.flush()

        granted = await billing.grant_paid_topups(session)
        await session.flush()

        assert len(granted) == 1
        assert await billing.balance_minor(session, merchant.id) == START.price_minor
        # Повторный проход воркера ничего не добавляет.
        assert await billing.grant_paid_topups(session) == []


class TestStarsTopUp:
    async def test_stars_payment_grants_the_package(self, session, merchant) -> None:
        await billing.grant_by_stars(session, merchant, START, charge_id="111", paid_stars=START.stars, currency="XTR")
        await session.flush()

        assert await billing.balance_minor(session, merchant.id) == START.price_minor

    async def test_repeated_delivery_does_not_grant_twice(self, session, merchant) -> None:
        """Telegram доставляет платёж повторно — пакет обязан начислиться раз."""
        await billing.grant_by_stars(session, merchant, START, charge_id="111", paid_stars=START.stars, currency="XTR")
        await session.flush()

        with pytest.raises(billing.BillingError, match="уже начислен"):
            await billing.grant_by_stars(session, merchant, START, charge_id="111", paid_stars=START.stars, currency="XTR")

        assert await billing.balance_minor(session, merchant.id) == START.price_minor

    async def test_similar_charge_ids_are_not_confused(self, session, merchant) -> None:
        """Платёж 123 и платёж 9123 — разные платежи.

        Внешняя ссылка сравнивается целиком, поэтому второй платёж не может
        быть сочтён повтором первого.
        """
        await billing.grant_by_stars(session, merchant, START, charge_id="123", paid_stars=START.stars, currency="XTR")
        await session.flush()
        await billing.grant_by_stars(
            session, merchant, START, charge_id="9123", paid_stars=START.stars, currency="XTR"
        )
        await session.flush()

        assert await billing.balance_minor(session, merchant.id) == 2 * START.price_minor

    async def test_underpaid_stars_are_refused(self, session, merchant) -> None:
        """Одна звезда вместо двухсот пятидесяти — это не покупка пакета.

        `payload` приходит от клиента, а сумму сообщает Telegram. Без сверки
        платёж на одну звезду начислил бы пакет целиком.
        """
        with pytest.raises(billing.BillingError, match="вместо"):
            await billing.grant_by_stars(
                session, merchant, START, charge_id="777", paid_stars=1, currency="XTR"
            )

        assert await billing.balance_minor(session, merchant.id) == 0

    async def test_not_stars_currency_is_refused(self, session, merchant) -> None:
        with pytest.raises(billing.BillingError, match="не в звёздах"):
            await billing.grant_by_stars(
                session,
                merchant,
                START,
                charge_id="778",
                paid_stars=START.stars,
                currency="USD",
            )

        assert await billing.balance_minor(session, merchant.id) == 0


class TestTariffScreen:
    async def test_screen_shows_quota_balance_and_prices(self, session, merchant) -> None:
        from invora.bot import rich

        state = await billing.quota_state(session, merchant)
        movements = await billing.ledger_movements(session, merchant.id)

        text = rich.plain_text(texts.tariff_screen(state, movements, packages=packages()))

        assert f"из {FREE_INVOICES_PER_MONTH}" in text
        assert format_price(packages()[0].price_minor) in text
        # В rich-версии «за инвойс» — заголовок столбца таблицы, поэтому
        # с заглавной: проверка ловит и пропажу таблицы, и пропажу столбца.
        assert "За инвойс" in text

    async def test_blocked_reason_is_shown(self, session, merchant) -> None:
        from invora.bot import rich

        wallet = await _wallet(session, merchant)
        await _spend_free_quota(session, merchant, wallet)
        state = await billing.quota_state(session, merchant)

        text = rich.plain_text(texts.tariff_screen(state, [], packages=packages()))

        assert "нельзя" in text
        assert "исчерпаны" in text

    async def test_grace_deadline_is_shown(self, session, merchant) -> None:
        from dataclasses import replace

        from invora.bot import rich

        state = await billing.quota_state(session, merchant)
        state = replace(state, grace_until=utcnow() + timedelta(days=2))

        text = rich.plain_text(texts.tariff_screen(state, [], packages=packages()))

        assert "продолжает" in text

    async def test_screen_opens_and_offers_both_payments(self, session, merchant) -> None:
        from invora.bot import rich

        callback = FakeCallbackQuery(data="menu:tariff", message=FakeMessage())
        await _service_wallet(session)
        settings = Settings(secret_key="", telegram_bot_token="123:abc")

        await handler.show_tariff(callback, session, merchant, settings)

        _, _, content, markup = callback.message.bot.edited[-1]
        text = rich.plain_text(content)
        assert "Тариф и баланс" in text
        assert "tariff:pay:crypto:start" in str(markup)
        assert "tariff:pay:stars:start" in str(markup)

    async def test_no_payment_methods_means_no_buttons(self, session, merchant) -> None:
        """Кнопка оплаты, которая ведёт в отказ, хуже её отсутствия."""
        callback = FakeCallbackQuery(data="menu:tariff", message=FakeMessage())
        settings = Settings(secret_key="", telegram_bot_token="")

        await handler.show_tariff(callback, session, merchant, settings)

        assert "tariff:pay:crypto" not in str(callback.message.bot.edited[-1][3])
        assert "tariff:pay:stars" not in str(callback.message.bot.edited[-1][3])

    async def test_two_networks_means_a_question_not_a_guess(
        self, session, merchant
    ) -> None:
        """Счёт выставляется в ОДНОЙ сети: выбирать её за покупателя нельзя.

        Раньше сеть бралась из настроек (первая в списке), и покупатель, у
        которого есть кошелёк только в TON, получал счёт в Tron. Теперь сеть
        спрашивают, если наши адреса есть в нескольких.
        """
        await _service_wallet(session, network="tron")
        await _service_wallet(session, network="bsc")
        callback = FakeCallbackQuery(
            data="tariff:pay:crypto:start", message=FakeMessage()
        )
        settings = Settings(secret_key="")

        await handler.pay_crypto(callback, session, merchant, settings)

        markup = str(callback.message.last_edit.markup)
        assert "tariff:net:start:tron" in markup
        assert "tariff:net:start:bsc" in markup
        # И ни одного счёта до выбора сети.
        assert (await session.execute(select(Invoice))).scalars().all() == []

    async def test_chosen_network_is_used_for_the_invoice(
        self, session, merchant
    ) -> None:
        await _service_wallet(session, network="tron")
        await _service_wallet(session, network="bsc")
        callback = FakeCallbackQuery(data="tariff:net:start:bsc", message=FakeMessage())
        settings = Settings(secret_key="")

        await handler.pay_crypto_in_network(callback, session, merchant, settings)

        invoice = (await session.execute(select(Invoice))).scalars().one()
        assert invoice.network == "bsc"
        assert "bsc" in callback.message.last_edit.text.lower()

    async def test_network_without_our_address_is_refused(
        self, session, merchant
    ) -> None:
        """Данные кнопки приходят извне: сети без нашего адреса не бывает."""
        await _service_wallet(session, network="tron")
        callback = FakeCallbackQuery(data="tariff:net:start:bsc", message=FakeMessage())
        settings = Settings(secret_key="")

        await handler.pay_crypto_in_network(callback, session, merchant, settings)

        assert callback.last_answer[0], "бот промолчал вместо объяснения"
        assert (await session.execute(select(Invoice))).scalars().all() == []

    async def test_address_remembered_earlier_is_enough_for_crypto(
        self, session, merchant
    ) -> None:
        """Кошелёк приёма заводится по уже запомненному адресу.

        Проверяется на экране тарифа: именно здесь исчезновение кнопки
        «оплатить криптой» было бы заметно как «сервис сломался».
        """
        from invora.db.models import WatchedAddress, WatchedKind

        session.add(
            WatchedAddress(
                network="tron",
                address=COMPANY_ADDRESS,
                address_norm=COMPANY_ADDRESS,
                label="Приём оплат",
                kind=WatchedKind.OURS,
            )
        )
        await session.flush()
        callback = FakeCallbackQuery(data="menu:tariff", message=FakeMessage())
        settings = Settings(secret_key="")

        await handler.show_tariff(callback, session, merchant, settings)

        assert "tariff:pay:crypto:start" in str(callback.message.bot.edited[-1][3])

    async def test_crypto_button_shows_the_invoice(self, session, merchant) -> None:
        callback = FakeCallbackQuery(
            data="tariff:pay:crypto:start", message=FakeMessage()
        )
        await _service_wallet(session)
        settings = Settings(secret_key="s3cret", public_base_url="https://invora.example")

        await handler.pay_crypto(callback, session, merchant, settings)

        text = callback.message.last_edit.text
        markup = str(callback.message.last_edit.markup)
        # Схемы идут кнопками через наш редирект: сама схема кнопкой Telegram
        # не ставится, а https-адрес редиректа — ставится и уводит в кошелёк.
        assert "/go/" in markup, "редирект-кнопки не появились"
        assert "Оплата пакета" in text
        assert "ровно эту сумму" in text
        # АДРЕС ОБЯЗАН БЫТЬ В ТЕКСТЕ. Здесь стояла обратная проверка —
        # «адрес должен быть в счёте, а не в подписи», — и она закрепляла
        # дыру: заплатить по этому экрану было некуда, потому что адрес
        # оставался только в записи счёта в базе. Человек видел сумму, сеть
        # и номер счёта. Нашлось при добавлении платёжных ссылок: без адреса
        # их тоже не построить.
        assert COMPANY_ADDRESS in text
        # СТРАХОВКА: если кнопка не сработает, человек должен видеть, что
        # адрес и сумма есть в самом сообщении. Без этой строки он решает,
        # что заплатить нельзя, и уходит.
        assert "Если кнопка кошелька не открылась" in text
        assert "скопируйте их вручную" in text
        # А https-ссылка кошелька идёт кнопкой.
        assert "link.trustwallet.com" in str(callback.message.last_edit.markup)
        # А схемы в тексте здесь НЕТ — и это верно для Tron: своего стандарта
        # ссылки у него нет, TronLink использует частное решение, а EIP-681
        # и Solana Pay к Tron не относятся. Схема появляется в сетях, где она
        # есть: это проверяется отдельно в `test_payment_links`.
        assert "ethereum:" not in text and "solana:" not in text

    async def test_check_before_payment_answers_without_granting(
        self, session, merchant, settings
    ) -> None:
        await _service_wallet(session)
        await billing.create_topup_invoice(session, merchant, START)
        await session.flush()
        callback = FakeCallbackQuery(data="tariff:check:start", message=FakeMessage())

        await handler.check_crypto(callback, session, merchant)

        assert await billing.balance_minor(session, merchant.id) == 0
        assert callback.last_answer[0], "бот промолчал вместо объяснения"

    async def test_check_after_payment_grants_and_reports(
        self, session, merchant, settings
    ) -> None:
        await _service_wallet(session)
        invoice, _ = await billing.create_topup_invoice(session, merchant, START)
        invoice.status = InvoiceStatus.PAID
        invoice.received_raw = invoice.amount_raw
        await session.flush()
        callback = FakeCallbackQuery(data="tariff:check:start", message=FakeMessage())

        await handler.check_crypto(callback, session, merchant)

        assert await billing.balance_minor(session, merchant.id) == START.price_minor
        assert "начислен" in callback.message.last_sent.text


class TestStarsInvoiceParameters:
    """Параметры звёздного счёта: их проверяет Telegram, и отказ не объясняет.

    Проверка появилась после первой живой оплаты звёздами: счёт не ушёл,
    а в чате было «внутренняя ошибка». Параметры оказались верными (дело было
    в настройке бота), но узнать это можно было только разбором кода — теперь
    неверное поле назовёт себя само.
    """

    def test_our_packages_fit_telegram_limits(self) -> None:
        from invora.bot.handlers.tariff import stars_invoice_problem

        for package in packages():
            problem = stars_invoice_problem(
                package,
                title=f"Пакет «{package.title}»",
                description=(
                    f"{package.invoices} инвойсов Invora за "
                    f"{format_price(package.price_minor)} {CURRENCY}"
                ),
                payload=f"pkg:{package.id}:1",
            )

            assert problem is None, f"{package.id}: {problem}"

    def test_long_title_is_found(self) -> None:
        """Заголовок длиннее 32 знаков Telegram отвергнет — ловим у себя."""
        from invora.bot.handlers.tariff import stars_invoice_problem

        problem = stars_invoice_problem(
            START, title="П" * 40, description="описание", payload="pkg:start:1"
        )

        assert problem is not None and "название" in problem

    def test_package_without_stars_price_is_found(self) -> None:
        from dataclasses import replace

        from invora.bot.handlers.tariff import stars_invoice_problem

        problem = stars_invoice_problem(
            replace(START, stars=0),
            title="Пакет",
            description="описание",
            payload="pkg:start:1",
        )

        assert problem is not None and "звёзд" in problem

    def test_aiogram_wrapper_is_removed_from_the_reason(self) -> None:
        """Владельцу нужна причина, а не название библиотеки."""
        from invora.bot.handlers.tariff import telegram_reason

        reason = telegram_reason(
            RuntimeError("Telegram server says - Bad Request: payments are not enabled")
        )

        assert reason.startswith("Bad Request")

    async def test_invoice_carries_one_price_and_the_chat(self, session, merchant) -> None:
        """Для звёзд нужна РОВНО одна позиция: это требование Telegram."""
        callback = FakeCallbackQuery(data="tariff:pay:stars:start", message=FakeMessage())

        await handler.pay_stars(
            callback, merchant, Settings(secret_key="", telegram_bot_token="123:abc")
        )

        call = callback.bot.invoice_calls[-1]
        assert call["currency"] == "XTR"
        assert len(call["prices"]) == 1
        assert call["prices"][0].amount == START.stars
        assert call["chat_id"] == callback.message.chat.id

    async def test_telegram_refusal_is_explained_to_the_owner(
        self, session, merchant
    ) -> None:
        """Отказ Telegram обязан называть причину, а не выглядеть сбоем.

        Так было на живой оплате: «внутренняя ошибка» не говорила ничего,
        и разбираться пришлось по коду и документации.
        """
        callback = FakeCallbackQuery(data="tariff:pay:stars:start", message=FakeMessage())
        callback.bot.fail_invoice = (
            "Telegram server says - Bad Request: payments are not enabled"
        )

        await handler.pay_stars(
            callback, merchant, Settings(secret_key="", telegram_bot_token="123:abc")
        )

        alert, visible = callback.last_answer
        assert visible is True
        assert "payments are not enabled" in alert, alert
        assert "BotFather" in callback.message.last_sent.text


class TestStarsFlow:
    async def test_stars_invoice_names_the_buyer(self, session, merchant) -> None:
        callback = FakeCallbackQuery(data="tariff:pay:stars:start", message=FakeMessage())
        settings = Settings(secret_key="", telegram_bot_token="123:abc")

        await handler.pay_stars(callback, merchant, settings)

        chat_id, payload, currency, amount = callback.bot.invoices[-1]
        assert currency == "XTR"
        assert amount == START.stars
        assert payload == f"pkg:{START.id}:{merchant.id}"

    async def test_stars_not_configured_is_refused(self, session, merchant) -> None:
        callback = FakeCallbackQuery(data="tariff:pay:stars:start", message=FakeMessage())
        settings = Settings(secret_key="", telegram_bot_token="")

        await handler.pay_stars(callback, merchant, settings)

        assert callback.bot.invoices == []
        assert callback.last_answer[1] is True, "отказ должен быть видимым"

    async def test_successful_payment_grants(self, session, merchant) -> None:
        message = FakeMessage()
        message.successful_payment = SimpleNamespace(
            invoice_payload=f"pkg:{START.id}:{merchant.id}",
            telegram_payment_charge_id="555",
            total_amount=START.stars,
            currency="XTR",
        )

        await handler.stars_paid(message, session, merchant)

        assert await billing.balance_minor(session, merchant.id) == START.price_minor
        assert "начислен" in message.last_sent.text

    async def test_payment_for_another_merchant_is_ignored(self, session, merchant) -> None:
        """Чужой платёж нельзя начислить себе."""
        other = Merchant(telegram_id=888_777, title="Другой")
        session.add(other)
        await session.flush()
        message = FakeMessage()
        message.successful_payment = SimpleNamespace(
            invoice_payload=f"pkg:{START.id}:{other.id}",
            telegram_payment_charge_id="556",
            total_amount=START.stars,
            currency="XTR",
        )

        await handler.stars_paid(message, session, merchant)

        assert await billing.balance_minor(session, merchant.id) == 0
        assert await billing.balance_minor(session, other.id) == 0

    async def test_repeated_successful_payment_does_not_double(self, session, merchant) -> None:
        message = FakeMessage()
        message.successful_payment = SimpleNamespace(
            invoice_payload=f"pkg:{START.id}:{merchant.id}",
            telegram_payment_charge_id="557",
            total_amount=START.stars,
            currency="XTR",
        )

        await handler.stars_paid(message, session, merchant)
        await handler.stars_paid(message, session, merchant)

        assert await billing.balance_minor(session, merchant.id) == START.price_minor

    async def test_pre_checkout_rejects_an_unknown_package(self) -> None:
        answers: list[dict] = []

        class Query:
            invoice_payload = "pkg:исчез:1"

            async def answer(self, **kwargs):  # noqa: ANN003, ANN202
                answers.append(kwargs)

        await handler.pre_checkout(Query(), Settings(secret_key=""))

        assert answers == [{"ok": False, "error_message": "Этот пакет больше не продаётся"}]

    async def test_pre_checkout_accepts_a_real_package(self) -> None:
        answers: list[dict] = []

        class Query:
            invoice_payload = f"pkg:{START.id}:1"

            async def answer(self, **kwargs):  # noqa: ANN003, ANN202
                answers.append(kwargs)

        await handler.pre_checkout(Query(), Settings(secret_key=""))

        assert answers == [{"ok": True}]
