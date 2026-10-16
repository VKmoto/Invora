"""Наши адреса, балансы бизнеса и учёт дохода.

Главное свойство, которое здесь проверяется: **деньги бизнеса не смешиваются
с балансом мерчанта**. Движения мерчанта и доход на наших адресах лежат
в одной таблице, и складывать их в один итог — прямая ошибка учёта.
"""

from __future__ import annotations

import dataclasses
from dataclasses import replace as dataclasses_replace

import pytest
from sqlalchemy import select

from invora.chains.base import TransferEvent
from invora.db.models import (
    AuditLog,
    LedgerEntry,
    LedgerKind,
    Merchant,
    WatchedAddress,
    WatchedKind,
    utcnow,
)
from invora.services import vault as service

TRON = "TASHBQEKKU1idGMM8kzEPMyhZLDGJHTH47"
TRON_OTHER = "TF2Hxh3wAqWdQrUp4572DapTypv6G9zANf"
BSC_TOKEN = "0x55d398326f99059ff775485246999027b3197955"
ADMIN_ID = 777


class TestRemember:
    async def test_address_is_normalized_and_stored(self, session) -> None:
        entry = await service.remember_address(
            session,
            network="tron",
            address=TRON,
            label="Приём оплат",
            kind=WatchedKind.OURS,
            admin_id=ADMIN_ID,
        )
        await session.flush()

        assert entry.address_norm == TRON
        assert entry.kind is WatchedKind.OURS
        action = (await session.execute(select(AuditLog))).scalars().one()
        assert action.action == "vault.remember"

    async def test_hex_address_gets_the_same_canonical_form(self, session) -> None:
        """Адрес в hex не должен стать ВТОРОЙ записью того же адреса."""
        first = await service.remember_address(
            session,
            network="tron",
            address=TRON,
            label="Первый",
            kind=WatchedKind.OURS,
            admin_id=ADMIN_ID,
        )
        # Тот же адрес в hex-форме с префиксом 41.
        from invora.chains.tron import b58check_decode

        hex_form = "41" + b58check_decode(TRON)[1:].hex()
        second = await service.remember_address(
            session,
            network="tron",
            address=hex_form,
            label="Второй",
            kind=WatchedKind.OURS,
            admin_id=ADMIN_ID,
        )
        await session.flush()

        assert second.id == first.id, "один адрес превратился в две записи"
        count = len((await session.execute(select(WatchedAddress))).scalars().all())
        assert count == 1
        assert second.label == "Второй", "подпись не обновилась"

    async def test_broken_address_is_refused(self, session) -> None:
        with pytest.raises(service.AdminError):
            await service.remember_address(
                session,
                network="tron",
                address="не адрес",
                label="",
                kind=WatchedKind.OURS,
                admin_id=ADMIN_ID,
            )

    async def test_unknown_network_is_refused(self, session) -> None:
        with pytest.raises(service.AdminError, match="не поддерживается"):
            await service.remember_address(
                session,
                network="dogecoin",
                address=TRON,
                label="",
                kind=WatchedKind.OURS,
                admin_id=ADMIN_ID,
            )

    async def test_solana_address_is_checked_too(self, session) -> None:
        """У каждой сети своя проверка: адрес TON не должен пройти как Solana."""
        with pytest.raises(service.AdminError):
            await service.remember_address(
                session,
                network="solana",
                address="0:852443f8599fe6a5da34fe43049ac4e0beb3071bb2bfb56635ea9421287c283a",
                label="",
                kind=WatchedKind.OURS,
                admin_id=ADMIN_ID,
            )


class TestList:
    async def test_only_ours_filter(self, session) -> None:
        await service.remember_address(
            session, network="tron", address=TRON, label="Наш",
            kind=WatchedKind.OURS, admin_id=ADMIN_ID,
        )
        await service.remember_address(
            session, network="tron", address=TRON_OTHER, label="Мерчанта",
            kind=WatchedKind.MERCHANT, admin_id=ADMIN_ID,
        )
        await session.flush()

        assert len(await service.list_addresses(session)) == 2
        ours = await service.list_addresses(session, only_ours=True)
        assert [row.label for row in ours] == ["Наш"]

    async def test_forget_removes_and_audits(self, session) -> None:
        entry = await service.remember_address(
            session, network="tron", address=TRON, label="Наш",
            kind=WatchedKind.OURS, admin_id=ADMIN_ID,
        )
        await service.forget_address(session, address_id=entry.id, admin_id=ADMIN_ID)
        await session.flush()

        assert await service.list_addresses(session) == []
        actions = {item.action for item in (await session.execute(select(AuditLog))).scalars()}
        assert "vault.forget" in actions

    async def test_forget_unknown_is_refused(self, session) -> None:
        with pytest.raises(service.AdminError, match="не найден"):
            await service.forget_address(session, address_id=404, admin_id=ADMIN_ID)


class TestAddressesForPackages:
    """Наш адрес — это и есть адрес приёма оплаты за пакеты.

    Раньше адреса приёма задавались ещё и переменной окружения, и это было
    дублирование: два списка расходятся, а расхождение здесь означает счёт
    за пакет, выставленный на адрес, которого владелец не ждёт. Проверки
    ниже держат один список: пульт.
    """

    async def test_our_address_becomes_a_wallet(self, session) -> None:
        from invora.db.models import Wallet
        from invora.services import billing

        entry = await service.remember_address(
            session,
            network="tron",
            address=TRON,
            label="Приём оплат",
            kind=WatchedKind.OURS,
            admin_id=ADMIN_ID,
        )
        await session.flush()

        # Неважно, кем именно нормализован адрес: важно, что кошелёк приёма
        # появился сам, а сети для оплаты пакетов берутся из него.
        assert entry.address_norm == TRON
        wallets = await billing.service_wallets(session)
        assert [wallet.address_norm for wallet in wallets] == [TRON]
        assert wallets[0].network == "tron"
        stored = list((await session.execute(select(Wallet))).scalars())
        assert len(stored) == 1

    async def test_repeated_adding_does_not_create_a_second_wallet(self, session) -> None:
        from invora.db.models import Wallet
        from invora.services import billing

        for _ in range(2):
            await service.remember_address(
                session,
                network="tron",
                address=TRON,
                label="Приём",
                kind=WatchedKind.OURS,
                admin_id=ADMIN_ID,
            )
            await session.flush()

        assert len(list((await session.execute(select(Wallet))).scalars())) == 1
        assert len(await billing.service_wallets(session)) == 1

    async def test_other_address_does_not_touch_our_wallets(self, session) -> None:
        """Чужой адрес — не наш: кошелька приёма он не создаёт (нужен для разбора)."""
        from invora.services import billing

        await service.remember_address(
            session,
            network="tron",
            address=TRON_OTHER,
            label="Клиент",
            kind=WatchedKind.OTHER,
            admin_id=ADMIN_ID,
        )
        await session.flush()

        assert await billing.service_wallets(session) == []

    async def test_address_added_before_the_link_is_picked_up(self, session) -> None:
        """Адрес мог быть в пульте ДО того, как появилась связь с приёмом.

        Такие адреса остались бы только наблюдаемыми, и оплата пакета криптой
        молча пропала бы: кнопка исчезла, а причины не видно нигде. Сверка
        заводит кошельки по уже запомненным адресам — и она идемпотентна,
        поэтому её можно звать при каждом открытии тарифа.
        """
        from invora.db.models import WatchedAddress
        from invora.services import billing

        session.add(
            WatchedAddress(
                network="tron",
                address=TRON,
                address_norm=TRON,
                label="Приём",
                kind=WatchedKind.OURS,
            )
        )
        await session.flush()
        assert await billing.service_wallets(session) == []

        created = await service.sync_service_wallets(session)

        assert created == 1
        wallets = await billing.service_wallets(session)
        assert [wallet.address_norm for wallet in wallets] == [TRON]
        assert await service.sync_service_wallets(session) == 0

    async def test_forgetting_our_address_stops_offering_it(self, session) -> None:
        """Убрал адрес — значит и оплату на него больше не принимаем."""
        from invora.services import billing

        entry = await service.remember_address(
            session,
            network="tron",
            address=TRON,
            label="Приём",
            kind=WatchedKind.OURS,
            admin_id=ADMIN_ID,
        )
        await session.flush()
        await service.forget_address(session, address_id=entry.id, admin_id=ADMIN_ID)
        await session.flush()

        assert await billing.service_wallets(session) == [], (
            "счёт за пакет выставлялся бы на удалённый адрес"
        )


class TestBalances:
    async def test_disabled_network_is_reported_not_hidden(self, session) -> None:
        """Сеть не включена — это видно на экране, а не выглядит как пустой счёт."""
        from invora.core.config import Settings

        entry = await service.remember_address(
            session, network="tron", address=TRON, label="Наш",
            kind=WatchedKind.OURS, admin_id=ADMIN_ID,
        )
        await session.flush()
        rows = await service.list_addresses(session)

        settings = Settings(secret_key="", tron_rpc_urls=[])
        result = await service.read_balances(settings, rows)

        assert result[0].error, "отсутствие сети не показано"
        assert "не включена" in (result[0].error or "")

    async def test_empty_list_makes_no_requests(self) -> None:
        from invora.core.config import Settings

        assert await service.read_balances(Settings(secret_key=""), []) == []


class TestCredit:
    @staticmethod
    def event(*, amount: int = 5_000_000, tx: str = "ab" * 32) -> TransferEvent:
        return TransferEvent(
            network="tron",
            contract="TR7NHqjeKQxGTCi8q8ZY4pL8otSzgjLj6t",
            from_address="TXFBqBbqJommqZf7BV8NNYzePh97UmJodJ",
            to_address=TRON,
            amount_raw=amount,
            tx_hash=tx,
            log_index=0,
            block_number=1,
        )

    async def test_credit_is_recorded_as_business_money(self, session) -> None:
        entry = await service.credit_transfer(
            session, event=self.event(), label="Приём оплат", admin_id=ADMIN_ID
        )
        await session.flush()

        assert entry.merchant_id is None, "доход бизнеса приписан мерчанту"
        assert entry.kind is LedgerKind.TOPUP
        assert entry.amount_minor == 5_000_000
        assert entry.currency == "USDT"
        actions = {item.action for item in (await session.execute(select(AuditLog))).scalars()}
        assert "vault.credit" in actions

    async def test_same_transfer_is_not_credited_twice(self, session) -> None:
        """Повторное зачисление удвоило бы доход."""
        event = self.event()
        await service.credit_transfer(session, event=event, label="", admin_id=ADMIN_ID)
        await session.flush()

        with pytest.raises(service.AdminError, match="уже зачислен"):
            await service.credit_transfer(session, event=event, label="", admin_id=ADMIN_ID)

        entries = (await session.execute(select(LedgerEntry))).scalars().all()
        assert len(entries) == 1

    async def test_database_itself_forbids_a_second_credit(self, session) -> None:
        """Защиту держит ИНДЕКС, а не проверка перед вставкой.

        Проверка перед вставкой от гонки не спасает: две одновременные
        попытки пройдут её обе. Поэтому вторая вставка с той же внешней
        ссылкой обязана упасть на уровне базы — иначе доход удвоится.
        """
        from sqlalchemy.exc import IntegrityError

        reference = "cd" * 32 + ":0"
        first = LedgerEntry(
            merchant_id=None,
            kind=LedgerKind.TOPUP,
            amount_minor=1,
            currency="USDT",
            external_ref=reference,
            description="первое",
        )
        session.add(first)
        await session.flush()

        session.add(
            LedgerEntry(
                merchant_id=None,
                kind=LedgerKind.TOPUP,
                amount_minor=1,
                currency="USDT",
                external_ref=reference,
                description="второе",
            )
        )
        with pytest.raises(IntegrityError):
            await session.flush()

    async def test_merchant_entries_without_reference_do_not_collide(
        self, session
    ) -> None:
        """Частичный индекс: движения без ссылки друг другу не мешают."""
        merchant = Merchant(telegram_id=556, title="Клиент")
        session.add(merchant)
        await session.flush()
        for _ in range(3):
            session.add(
                LedgerEntry(
                    merchant_id=merchant.id,
                    kind=LedgerKind.TOPUP,
                    amount_minor=100,
                    currency="RUB",
                    external_ref=None,
                )
            )
        await session.flush()

        count = len((await session.execute(select(LedgerEntry))).scalars().all())
        assert count == 3

    async def test_business_balance_excludes_merchant_money(self, session) -> None:
        """ГЛАВНОЕ СВОЙСТВО: итог бизнеса и баланс мерчанта не складываются."""
        merchant = Merchant(telegram_id=555, title="Клиент")
        session.add(merchant)
        await session.flush()
        # Движение мерчанта: он пополнил свой баланс.
        session.add(
            LedgerEntry(
                merchant_id=merchant.id,
                kind=LedgerKind.TOPUP,
                amount_minor=100_000,
                currency="RUB",
                description="пополнение мерчанта",
            )
        )
        await session.flush()
        # Доход бизнеса: пришло на наш адрес.
        await service.credit_transfer(
            session, event=self.event(amount=7_000_000), label="", admin_id=ADMIN_ID
        )
        await session.flush()

        totals = await service.business_balance(session)

        # Тройка (монета, знаков, сумма): знаковость обязана быть рядом
        # с суммой, иначе её нечем прочитать.
        assert totals == [("USDT", 6, 7_000_000)], (
            "в доход бизнеса попало движение мерчанта"
        )

    async def test_scales_of_one_symbol_do_not_merge(self, session) -> None:
        """USDT в Tron (6 знаков) и в BSC (18) — разные суммы, а не одна.

        Сложив их под общим названием, мы получили бы число без смысла
        и показали бы его как баланс бизнеса.
        """
        tron_event = self.event(amount=5_000_000)
        bsc_event = TransferEvent(
            network="bsc",
            contract=BSC_TOKEN,
            from_address="0x" + "11" * 20,
            to_address="0x" + "22" * 20,
            amount_raw=5 * 10**18,
            tx_hash="ee" * 32,
            log_index=0,
            block_number=1,
        )
        await service.credit_transfer(
            session, event=tron_event, label="", admin_id=ADMIN_ID
        )
        await service.credit_transfer(
            session, event=bsc_event, label="", admin_id=ADMIN_ID
        )
        await session.flush()

        totals = await service.business_balance(session)

        assert ("USDT", 6, 5_000_000) in totals
        assert ("USDT", 18, 5 * 10**18) in totals
        assert len(totals) == 2, "разные знаковости слились в один итог"

    async def test_session_stays_usable_after_a_refused_duplicate(self, session) -> None:
        """После отказа «уже зачислен» транзакция обязана остаться годной.

        Иначе следующая же фиксация падала бы с «transaction is rolled back»,
        и оператор видел бы ошибку вместо понятного отказа.
        """
        event = self.event()
        await service.credit_transfer(session, event=event, label="", admin_id=ADMIN_ID)
        await session.flush()

        with pytest.raises(service.AdminError):
            await service.credit_transfer(
                session, event=event, label="", admin_id=ADMIN_ID
            )

        # Проверка, что сессия жива: обычный запрос после отказа.
        assert await service.business_balance(session) == [("USDT", 6, 5_000_000)]

    async def test_different_logs_of_one_transaction_are_distinct(self, session) -> None:
        """Два перевода в одной транзакции — это два разных перевода.

        Сравнение по вхождению подстроки запретило бы зачислить второй:
        «хеш:1» входит в «хеш:11».
        """
        first = self.event(tx="ab" * 32, amount=1_000_000)
        second = dataclasses_replace(first, log_index=11, amount_raw=2_000_000)
        await service.credit_transfer(session, event=first, label="", admin_id=ADMIN_ID)
        await service.credit_transfer(session, event=second, label="", admin_id=ADMIN_ID)
        await session.flush()

        assert await service.business_balance(session) == [("USDT", 6, 3_000_000)]

    async def test_native_coin_is_named_properly(self, session) -> None:
        """Монета сети называется своим именем, а не «UNKNOWN»/«NATIVE».

        У настоящих переводов контракт помечен как `native`, и раньше такая
        запись попала бы в учёт под именем «UNKNOWN» — то есть деньги бизнеса
        лежали бы под неверным названием.
        """
        from dataclasses import replace

        from invora.chains.base import NATIVE_CONTRACT

        entry = await service.credit_transfer(
            session,
            event=replace(self.event(), contract=NATIVE_CONTRACT),
            label="Газ",
            admin_id=ADMIN_ID,
        )
        assert (entry.currency, entry.decimals) == ("TRX", 6)

    async def test_empty_contract_is_also_native(self, session) -> None:
        from dataclasses import replace

        entry = await service.credit_transfer(
            session, event=replace(self.event(), contract=""), label="", admin_id=ADMIN_ID
        )
        assert (entry.currency, entry.decimals) == ("TRX", 6)

    def test_asset_of_knows_scale_per_network(self) -> None:
        """Один символ — разная знаковость в разных сетях. Это и есть причина,
        по которой знаковость хранится в записи учёта."""
        assert service.asset_of(BSC_TOKEN) == ("USDT", 18)
        assert service.asset_of("", "ton") == ("TON", 9)
        assert service.asset_of("", "solana") == ("SOL", 9)
        assert service.asset_of("", "bsc") == ("BNB", 18)

    def test_unknown_contract_is_not_silently_named(self) -> None:
        """Неизвестный контракт нельзя выдавать за известный актив."""
        assert service.symbol_of("0x" + "ff" * 20) == "UNKNOWN"
        assert service.symbol_of(BSC_TOKEN) == "USDT"
