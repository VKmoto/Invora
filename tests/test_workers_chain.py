"""Тесты воркеров цепочки: курсор, матчер Tron, конфирмер с реоргом.

Воркеры открывают собственные сессии, поэтому данные готовятся отдельными
сессиями с явным commit — на in-memory SQLite с StaticPool параллельные
сессии делили бы одно соединение.

Курсор в тестах выставляется явно: новый курсор встаёт у вершины цепи и
историю не сканирует (так и задумано), а тестам нужен контроль над точкой
старта.
"""

from __future__ import annotations

import dataclasses
import secrets
from decimal import Decimal

from sqlalchemy import select

from invora.chains.base import RangeResult, TransferEvent
from invora.core.money import Asset, to_raw
from invora.core.security import generate_webhook_secret
from invora.db.models import (
    ChainCursor,
    Invoice,
    InvoiceEvent,
    InvoiceStatus,
    Merchant,
    Transaction,
    TransactionStatus,
    UnmatchedTransfer,
    Wallet,
    WalletMode,
    WebhookDelivery,
)
from invora.services.invoices import create_invoice
from invora.services.webhooks import EVENT_PAYMENT_CONFIRMED, EVENT_PAYMENT_REVERTED
from invora.workers.confirmer import Confirmer
from invora.workers.cursor import get_or_init_cursor, next_range
from invora.workers.matcher import ChainMatcher, load_bindings

USDT_CONTRACT = "TR7NHqjeKQxGTCi8q8ZY4pL8otSzgjLj6t"
PAYER = "TXFBqBbqJommqZf7BV8NNYzePh97UmJodJ"
WEBHOOK_URL = "https://bot.example.com/invora/webhook"
USDT = Asset(network="tron", symbol="USDT", contract=USDT_CONTRACT, decimals=6)
TEN_USDT = to_raw(Decimal("10"), 6)


async def seed(
    factory, *, secret_box=None, webhook: bool = False, cursor_block: int | None = 49
) -> tuple[int, int]:
    async with factory() as session:
        merchant = Merchant(telegram_id=900_001, title="Бот")
        if webhook and secret_box is not None:
            merchant.webhook_url = WEBHOOK_URL
            merchant.webhook_secret_enc = secret_box.encrypt(generate_webhook_secret())
        session.add(merchant)
        await session.flush()
        wallet = Wallet(
            merchant_id=merchant.id,
            network="tron",
            asset="USDT",
            address=USDT_CONTRACT,
            address_norm=USDT_CONTRACT,
            mode=WalletMode.AMOUNT,
        )
        session.add(wallet)
        if cursor_block is not None:
            session.add(ChainCursor(network="tron", last_scanned_block=cursor_block))
        await session.commit()
        return merchant.id, wallet.id


async def make_invoice(factory, *, confirmations_required: int = 19) -> tuple[int, int, str]:
    async with factory() as session:
        merchant = (await session.execute(select(Merchant))).scalars().first()
        wallet = (await session.execute(select(Wallet))).scalars().first()
        invoice, _, _ = await create_invoice(
            session,
            merchant=merchant,
            wallet=wallet,
            asset=USDT,
            amount_base_raw=TEN_USDT,
            confirmations_required=confirmations_required,
            ttl_seconds=1800,
            tolerance_bps=100,
        )
        await session.commit()
        return invoice.id, invoice.amount_raw, invoice.public_id


async def cursor_of(factory) -> int | None:
    async with factory() as session:
        stored = await session.get(ChainCursor, "tron")
        return stored.last_scanned_block if stored else None


def transfer(
    amount_raw: int,
    *,
    block_number: int,
    block_hash: str | None = None,
    log_index: int = 0,
) -> TransferEvent:
    return TransferEvent(
        network="tron",
        contract=USDT_CONTRACT,
        from_address=PAYER,
        to_address=USDT_CONTRACT,
        amount_raw=amount_raw,
        tx_hash=secrets.token_hex(32),
        log_index=log_index,
        block_number=block_number,
        block_hash=block_hash,
    )


class TestCursor:
    def test_next_range_respects_safe_lag(self) -> None:
        # Блок у самой вершины читать нельзя: он ещё может быть заменён.
        assert next_range(0, 100, safe_lag=1, max_blocks=50) == (1, 50)
        assert next_range(95, 100, safe_lag=1, max_blocks=50) == (96, 99)

    def test_next_range_respects_max_blocks(self) -> None:
        assert next_range(0, 10_000, safe_lag=1, max_blocks=50) == (1, 50)

    def test_next_range_empty_at_head(self) -> None:
        from_block, to_block = next_range(99, 100, safe_lag=1, max_blocks=50)
        assert to_block < from_block  # сканировать нечего

    async def test_cursor_starts_near_head_not_at_zero(self, session_factory) -> None:
        async with session_factory() as session:
            cursor = await get_or_init_cursor(session, "tron", 5_000_000, start_lag=1)
            await session.commit()
            # Сканировать Tron с нуля — десятки миллионов блоков.
            assert cursor.last_scanned_block == 4_999_999

    async def test_existing_cursor_is_not_reset(self, session_factory) -> None:
        async with session_factory() as session:
            await get_or_init_cursor(session, "tron", 1_000, start_lag=1)
            await session.commit()
        async with session_factory() as session:
            again = await get_or_init_cursor(session, "tron", 9_999_999, start_lag=1)
            assert again.last_scanned_block == 999


class TestBindings:
    async def test_verified_wallet_is_bound(self, session_factory) -> None:
        await seed(session_factory)
        async with session_factory() as session:
            bindings = await load_bindings(session, "tron")
        assert USDT_CONTRACT in bindings
        assert bindings[USDT_CONTRACT].contract == USDT_CONTRACT

    async def test_unverified_asset_wallet_is_skipped(
        self, session_factory, unverified_asset
    ) -> None:
        """Кошелёк с непроверенным контрактом не должен принимать платежи."""
        async with session_factory() as session:
            merchant = Merchant(telegram_id=900_002, title="TON")
            session.add(merchant)
            await session.flush()
            session.add(
                Wallet(
                    merchant_id=merchant.id,
                    network=unverified_asset.network,
                    asset=unverified_asset.symbol,  # в реестре есть, но не подтверждён
                    address="EQCxE6mUtQJKFnGfaROTKOt1lZbDiiX1kCixRv7Nw2Id_sDs",
                    address_norm="EQCxE6mUtQJKFnGfaROTKOt1lZbDiiX1kCixRv7Nw2Id_sDs",
                )
            )
            await session.commit()
        async with session_factory() as session:
            assert await load_bindings(session, unverified_asset.network) == {}


class TestMatcher:
    async def test_matches_transfer_and_advances_cursor(self, session_factory, fake_tron) -> None:
        await seed(session_factory)
        invoice_id, amount_raw, _ = await make_invoice(session_factory)
        client = fake_tron(latest=100, blocks={50: [transfer(amount_raw, block_number=50)]})
        matcher = ChainMatcher(
            session_factory=session_factory, client=client, start_lag=1, safe_lag=1
        )

        result = await matcher.scan_once()

        assert result.matched == 1
        assert result.from_block == 50
        assert result.cursor == 99  # дочитали до безопасной вершины

        async with session_factory() as session:
            invoice = await session.get(Invoice, invoice_id)
            assert invoice.received_raw == amount_raw
            assert invoice.status is InvoiceStatus.CONFIRMING

    async def test_second_pass_does_not_rescan(self, session_factory, fake_tron) -> None:
        await seed(session_factory)
        _, amount_raw, _ = await make_invoice(session_factory)
        client = fake_tron(latest=100, blocks={50: [transfer(amount_raw, block_number=50)]})
        matcher = ChainMatcher(
            session_factory=session_factory, client=client, start_lag=1, safe_lag=1
        )

        await matcher.scan_once()
        first_pass = list(client.requested_blocks)

        client.latest = 160
        await matcher.scan_once()
        second_pass = client.requested_blocks[len(first_pass) :]

        assert first_pass == list(range(50, 100))
        # Потолок прохода — 50 блоков, поэтому 100..149, а не до вершины.
        assert second_pass == list(range(100, 150))
        assert 50 not in second_pass

    async def test_duplicate_log_is_not_counted_twice(self, session_factory, fake_tron) -> None:
        """Повторное сканирование того же блока не должно удваивать зачисление."""
        await seed(session_factory)
        invoice_id, amount_raw, _ = await make_invoice(session_factory)
        event = transfer(amount_raw, block_number=50)
        client = fake_tron(latest=100, blocks={50: [event]})
        matcher = ChainMatcher(
            session_factory=session_factory, client=client, start_lag=1, safe_lag=1
        )
        await matcher.scan_once()

        # Откатываем курсор назад: тот же блок читается снова.
        async with session_factory() as session:
            stored = await session.get(ChainCursor, "tron")
            stored.last_scanned_block = 49
            await session.commit()
        second = await matcher.scan_once()

        assert second.duplicates == 1
        assert second.matched == 0
        async with session_factory() as session:
            invoice = await session.get(Invoice, invoice_id)
            assert invoice.received_raw == amount_raw

    async def test_transfer_to_unknown_address_is_filtered_before_matching(
        self, session_factory, fake_tron
    ) -> None:
        """Фильтр по нашим адресам применяется в адаптере, а не в матчере."""
        await seed(session_factory)
        _, amount_raw, _ = await make_invoice(session_factory)
        stranger = dataclasses.replace(transfer(amount_raw, block_number=50), to_address=PAYER)
        client = fake_tron(latest=60, blocks={50: [stranger]})
        matcher = ChainMatcher(
            session_factory=session_factory, client=client, start_lag=1, safe_lag=1
        )

        result = await matcher.scan_once()

        assert result.transfers_seen == 0
        assert result.matched == 0
        # Матчер не должен просить у сети чужие адреса.
        assert client.requested_addresses == [{USDT_CONTRACT}]

    async def test_foreign_contract_rejected(self, session_factory, fake_tron) -> None:
        """Фейковый «USDT» с другого контракта не должен закрывать инвойс."""
        await seed(session_factory)
        invoice_id, amount_raw, _ = await make_invoice(session_factory)
        fake = dataclasses.replace(transfer(amount_raw, block_number=50), contract=PAYER)
        client = fake_tron(latest=60, blocks={50: [fake]})
        matcher = ChainMatcher(
            session_factory=session_factory, client=client, start_lag=1, safe_lag=1
        )

        result = await matcher.scan_once()

        assert result.rejected == 1
        async with session_factory() as session:
            invoice = await session.get(Invoice, invoice_id)
            assert invoice.received_raw == 0

    async def test_unmatched_transfer_is_not_lost(self, session_factory, fake_tron) -> None:
        await seed(session_factory)
        first_id, first_amount, _ = await make_invoice(session_factory)
        second_id, second_amount, _ = await make_invoice(session_factory)
        # Круглая сумма без хвоста при двух активных инвойсах — угадывать нельзя.
        assert TEN_USDT != first_amount
        assert TEN_USDT != second_amount

        client = fake_tron(latest=60, blocks={50: [transfer(TEN_USDT, block_number=50)]})
        matcher = ChainMatcher(
            session_factory=session_factory, client=client, start_lag=1, safe_lag=1
        )

        result = await matcher.scan_once()

        assert result.unmatched == 1
        async with session_factory() as session:
            stored = (await session.execute(select(UnmatchedTransfer))).scalars().all()
            assert len(stored) == 1
            assert stored[0].amount_raw == TEN_USDT
            for invoice_id in (first_id, second_id):
                invoice = await session.get(Invoice, invoice_id)
                assert invoice.received_raw == 0

    async def test_rpc_failure_keeps_cursor(self, session_factory, fake_tron) -> None:
        """Пропущенный блок — потерянный платёж, поэтому курсор не двигается."""
        await seed(session_factory)
        await make_invoice(session_factory)
        client = fake_tron(latest=100, blocks={50: []}, fail_blocks={52})
        matcher = ChainMatcher(
            session_factory=session_factory, client=client, start_lag=1, safe_lag=1
        )

        result = await matcher.scan_once()

        assert result.stopped_early is True
        assert result.cursor == 51  # последний успешно прочитанный блок
        assert await cursor_of(session_factory) == 51
        assert 53 not in client.requested_blocks

    async def test_resumes_from_cursor_after_failure(self, session_factory, fake_tron) -> None:
        await seed(session_factory)
        invoice_id, amount_raw, _ = await make_invoice(session_factory)
        failing = fake_tron(latest=100, blocks={50: [transfer(amount_raw, block_number=50)]}, fail_blocks={51})
        matcher = ChainMatcher(
            session_factory=session_factory, client=failing, start_lag=1, safe_lag=1
        )
        await matcher.scan_once()
        assert await cursor_of(session_factory) == 50

        recovered = fake_tron(latest=100, blocks={50: [transfer(amount_raw, block_number=50)]})
        matcher = ChainMatcher(
            session_factory=session_factory, client=recovered, start_lag=1, safe_lag=1
        )
        await matcher.scan_once()

        # Проход продолжился с 51, а не с нуля.
        assert recovered.requested_blocks[0] == 51
        async with session_factory() as session:
            invoice = await session.get(Invoice, invoice_id)
            assert invoice.status is InvoiceStatus.CONFIRMING

    async def test_no_wallets_does_no_work(self, session_factory, fake_tron) -> None:
        client = fake_tron(latest=100)
        matcher = ChainMatcher(session_factory=session_factory, client=client)
        result = await matcher.scan_once()
        assert result.did_work is False
        assert client.requested_blocks == []


class TestFreshCursor:
    """Путь «курсора ещё нет» — единственный, который бывает при первом запуске.

    Все прочие тесты заводили курсор заранее (см. `seed(cursor_block=49)`),
    и именно поэтому не видели дефекта: матчер создавал курсор заново в каждом
    проходе, ставил его ровно на границу подтверждений, получал пустой диапазон
    и не читал **ни одного блока**. В проде это означало бы ноль найденных
    платежей при полностью зелёном наборе тестов.

    Нашлось при первом запуске воркера на живой цепи. Тесты ниже закрывают
    ровно эту дыру.
    """

    async def test_first_pass_persists_cursor(
        self, session_factory, fake_tron
    ) -> None:
        """Первый проход может не читать блоки, но курсор обязан сохраниться."""
        await seed(session_factory, cursor_block=None)
        client = fake_tron(latest=100)
        matcher = ChainMatcher(
            session_factory=session_factory, client=client, start_lag=1, safe_lag=1
        )

        result = await matcher.scan_once()

        assert await cursor_of(session_factory) is not None, (
            "курсор не сохранён: следующий проход создаст его заново и снова "
            "ничего не прочитает"
        )
        assert result.error is None

    async def test_second_pass_actually_reads_blocks(
        self, session_factory, fake_tron
    ) -> None:
        """Сканирование обязано начаться со второго прохода.

        Именно это и было сломано: курсор не сохранялся, поэтому каждый проход
        повторял первый и не читал ничего.
        """
        await seed(session_factory, cursor_block=None)
        client = fake_tron(latest=100)
        matcher = ChainMatcher(
            session_factory=session_factory, client=client, start_lag=1, safe_lag=1
        )

        first = await matcher.scan_once()
        client.latest = 110
        second = await matcher.scan_once()

        assert second.scanned_blocks > 0, "матчер не прочитал ни одного блока"
        assert client.requested_blocks, "ни одного запроса к цепи"
        assert second.cursor > first.cursor, "курсор не двигается"

    async def test_payment_is_found_after_fresh_start(
        self, session_factory, fake_tron
    ) -> None:
        """Главное следствие дефекта: платёж не находился вообще."""
        await seed(session_factory, cursor_block=None)
        invoice_id, amount_raw, _ = await make_invoice(session_factory)
        client = fake_tron(latest=100, blocks={105: [transfer(amount_raw, block_number=105)]})
        matcher = ChainMatcher(
            session_factory=session_factory, client=client, start_lag=1, safe_lag=1
        )

        await matcher.scan_once()  # заводит курсор на границе
        client.latest = 110  # цепь ушла вперёд, блок с платежом стал доступен
        result = await matcher.scan_once()

        assert result.matched == 1, "платёж не найден после чистого старта"
        assert result.transfers_seen == 1
        async with session_factory() as session:
            invoice = await session.get(Invoice, invoice_id)
            assert invoice.received_raw == amount_raw

    async def test_no_db_transaction_spans_chain_calls(
        self, session_factory, fake_tron
    ) -> None:
        """Во время сетевых вызовов соединение с базой не удерживается.

        Проверяется прямо: в момент чтения цепи не должно быть открыто ни одной
        сессии. Иначе управляемая база за пулером закрывает простаивающее
        соединение, и проход падает с «connection is closed» посреди работы —
        это воспроизвелось на живой базе Amvera.
        """
        await seed(session_factory, cursor_block=None)
        client = fake_tron(latest=100, blocks={})

        open_sessions: list[object] = []
        observed: list[int] = []
        real_factory = session_factory

        class TrackingSession:
            """Обёртка, которая помнит, открыта ли сессия прямо сейчас."""

            def __init__(self) -> None:
                self._inner = real_factory()

            async def __aenter__(self):
                session = await self._inner.__aenter__()
                open_sessions.append(self)
                return session

            async def __aexit__(self, *exc):
                if self in open_sessions:
                    open_sessions.remove(self)
                return await self._inner.__aexit__(*exc)

        original = client.transfers_in_range

        async def spy(from_block, to_block, addresses):
            observed.append(len(open_sessions))
            return await original(from_block, to_block, addresses)

        client.transfers_in_range = spy  # type: ignore[method-assign]
        matcher = ChainMatcher(
            session_factory=TrackingSession,
            client=client,
            start_lag=1,
            safe_lag=1,
        )

        await matcher.scan_once()
        client.latest = 120
        await matcher.scan_once()

        assert observed, "чтение цепи не выполнялось"
        assert all(count == 0 for count in observed), (
            f"во время чтения цепи открыто сессий: {observed}"
        )


class TestConfirmer:
    async def test_promotes_to_paid_and_queues_webhook(
        self, session_factory, secret_box, fake_tron
    ) -> None:
        await seed(session_factory, secret_box=secret_box, webhook=True)
        invoice_id, amount_raw, public_id = await make_invoice(
            session_factory, confirmations_required=19
        )
        block = transfer(amount_raw, block_number=50, block_hash="hash-50")
        await ChainMatcher(
            session_factory=session_factory,
            client=fake_tron(latest=50, blocks={49: [], 50: [block]}),
            start_lag=1,
            safe_lag=0,
        ).scan_once()

        confirmer = Confirmer(
            session_factory=session_factory, client=fake_tron(latest=100, hashes={50: "hash-50"})
        )
        result = await confirmer.run_once()

        assert result.invoices_paid == 1
        assert result.notifications_queued == 1
        # Две сверки хеша: одна перед подтверждением (чтобы не подтвердить
        # перевод из выброшенного блока), вторая — по окну проверки реоргов.
        assert result.hashes_checked == 2
        async with session_factory() as session:
            invoice = await session.get(Invoice, invoice_id)
            assert invoice.status is InvoiceStatus.PAID
            assert invoice.paid_at is not None
            delivery = (await session.execute(select(WebhookDelivery))).scalars().one()
            assert delivery.event_type == EVENT_PAYMENT_CONFIRMED
            assert delivery.payload["invoice_id"] == public_id
            assert delivery.payload["confirmations"] == 51

    async def test_stays_confirming_below_threshold(self, session_factory, fake_tron) -> None:
        await seed(session_factory, cursor_block=94)
        invoice_id, amount_raw, _ = await make_invoice(session_factory, confirmations_required=19)
        block = transfer(amount_raw, block_number=95, block_hash="hash-95")
        await ChainMatcher(
            session_factory=session_factory,
            client=fake_tron(latest=95, blocks={95: [block]}),
            start_lag=1,
            safe_lag=0,
        ).scan_once()

        result = await Confirmer(
            session_factory=session_factory, client=fake_tron(latest=100)
        ).run_once()

        assert result.invoices_paid == 0
        async with session_factory() as session:
            invoice = await session.get(Invoice, invoice_id)
            assert invoice.status is InvoiceStatus.CONFIRMING
            tx = (await session.execute(select(Transaction))).scalars().one()
            assert tx.confirmations == 6
            assert tx.status is TransactionStatus.CONFIRMING

    async def test_reorg_reverts_payment(self, session_factory, secret_box, fake_tron) -> None:
        """Переписанная цепь обязана откатить платёж: мерчант мог выдать товар."""
        await seed(session_factory, secret_box=secret_box, webhook=True)
        invoice_id, amount_raw, _ = await make_invoice(session_factory, confirmations_required=19)
        block = transfer(amount_raw, block_number=50, block_hash="hash-50")
        await ChainMatcher(
            session_factory=session_factory,
            client=fake_tron(latest=50, blocks={49: [], 50: [block]}),
            start_lag=1,
            safe_lag=0,
        ).scan_once()

        client = fake_tron(latest=100, hashes={50: "hash-50"})
        confirmer = Confirmer(session_factory=session_factory, client=client)
        assert (await confirmer.run_once()).invoices_paid == 1

        # Цепь переписали: на той же высоте уже другой блок.
        client.hashes[50] = "hash-50-REORGED"
        result = await confirmer.run_once()

        assert result.transactions_reorged == 1
        async with session_factory() as session:
            invoice = await session.get(Invoice, invoice_id)
            assert invoice.status is InvoiceStatus.PENDING
            assert invoice.received_raw == 0
            assert invoice.paid_at is None

            tx = (await session.execute(select(Transaction))).scalars().one()
            assert tx.status is TransactionStatus.REORGED
            assert tx.reorged_at is not None

            events = (
                (await session.execute(select(InvoiceEvent).order_by(InvoiceEvent.id)))
                .scalars()
                .all()
            )
            assert ("paid", "pending") in [(e.from_status, e.to_status) for e in events]

            kinds = [
                d.event_type for d in (await session.execute(select(WebhookDelivery))).scalars()
            ]
            assert EVENT_PAYMENT_CONFIRMED in kinds
            assert EVENT_PAYMENT_REVERTED in kinds

    async def test_reorg_at_the_threshold_is_caught_before_confirmation(
        self, session_factory, secret_box, fake_tron
    ) -> None:
        """Откат блока, случившийся ДО подтверждения, ловится — и БЕЗ «оплачено».

        ЗАЧЕМ ОТДЕЛЬНАЯ ПРОВЕРКА. Подтверждения считаются арифметикой
        от вершины цепи: `latest − блок + 1`. Значит перевод из блока, который
        сеть уже выбросила, по высоте дойдёт до порога и был бы подтверждён —
        как будто ничего не случилось. Раньше так и было: перевод подтверждался,
        мерчанту уходило `payment.confirmed`, и только потом, в том же проходе,
        сверка хешей откатывала платёж и отправляла `payment.reverted`.
        Мерчант, выдающий товар автоматически по первому событию, успевал
        его выдать.

        Теперь хеш сверяется ДО подтверждения, и мерчант не получает
        `payment.confirmed` вовсе: только `payment.reverted`. Проверка
        закрепляет именно это — от неё зависит цена ошибки, а заметить
        возврат прежнего поведения было бы нечем.
        """
        await seed(session_factory, secret_box=secret_box, webhook=True)
        invoice_id, amount_raw, _ = await make_invoice(
            session_factory, confirmations_required=19
        )
        # Матчер прочитал блок 50 и запомнил его хеш.
        block = transfer(amount_raw, block_number=50, block_hash="hash-50")
        await ChainMatcher(
            session_factory=session_factory,
            client=fake_tron(latest=50, blocks={49: [], 50: [block]}),
            start_lag=1,
            safe_lag=0,
        ).scan_once()

        # Пока перевод набирал подтверждения, блок 50 переписали: у цепи
        # на этой высоте уже другой хеш.
        client = fake_tron(latest=68, hashes={50: "hash-50-REORGED"})
        result = await Confirmer(session_factory=session_factory, client=client).run_once()

        assert result.invoices_paid == 0, "подтверждён перевод из выброшенного блока"
        assert result.transactions_confirmed == 0
        assert result.transactions_reorged == 1, "откат не пойман"

        async with session_factory() as session:
            invoice = await session.get(Invoice, invoice_id)
            # Никакого «оплачено» не остаётся: откат случился до подтверждения.
            assert invoice.status is InvoiceStatus.PENDING
            assert invoice.paid_at is None
            assert invoice.received_raw == 0

            kinds = [
                d.event_type
                for d in (await session.execute(select(WebhookDelivery))).scalars()
            ]
            # Только откат: «товар можно выдавать» по этому переводу
            # не уходило вовсе — в этом и смысл сверки до подтверждения.
            assert kinds == [EVENT_PAYMENT_REVERTED], kinds

    async def test_confirmation_waits_when_the_hash_cannot_be_read(
        self, session_factory, fake_tron
    ) -> None:
        """Хеш не прочитан — подтверждение придерживается, а не гадается.

        По сбою узла откатывать нельзя: так теряются настоящие деньги. Вслепую
        подтверждать тоже нельзя: так выдаётся товар по деньгам, которых в цепи
        уже нет. Поэтому подтверждение ждёт — но не бесконечно: после запаса
        оно всё же происходит, с записью в журнал «подтверждено без проверки».
        Иначе молчание узла остановило бы подтверждения вовсе.
        """
        from invora.workers.confirmer import UNVERIFIED_HASH_GRACE_BLOCKS

        await seed(session_factory)
        invoice_id, amount_raw, _ = await make_invoice(
            session_factory, confirmations_required=19
        )
        block = transfer(amount_raw, block_number=50, block_hash="hash-50")
        await ChainMatcher(
            session_factory=session_factory,
            client=fake_tron(latest=50, blocks={49: [], 50: [block]}),
            start_lag=1,
            safe_lag=0,
        ).scan_once()

        # Узел отвечает, но хеша не отдаёт: спросить нечего.
        client = fake_tron(latest=68, hashes={50: None})
        confirmer = Confirmer(session_factory=session_factory, client=client)

        held = await confirmer.run_once()

        assert held.invoices_paid == 0, "подтверждено вслепую"
        assert held.transactions_reorged == 0, "откат по незнанию"
        async with session_factory() as session:
            invoice = await session.get(Invoice, invoice_id)
            assert invoice.status is InvoiceStatus.CONFIRMING

        # Запас исчерпан: подтверждаем, но это видно в журнале.
        client.latest = 68 + UNVERIFIED_HASH_GRACE_BLOCKS
        released = await confirmer.run_once()

        assert released.invoices_paid == 1
        async with session_factory() as session:
            invoice = await session.get(Invoice, invoice_id)
            assert invoice.status is InvoiceStatus.PAID

    async def test_repeated_run_does_not_double_revert(
        self, session_factory, secret_box, fake_tron
    ) -> None:
        await seed(session_factory, secret_box=secret_box, webhook=True)
        invoice_id, amount_raw, _ = await make_invoice(session_factory, confirmations_required=19)
        block = transfer(amount_raw, block_number=50, block_hash="hash-50")
        await ChainMatcher(
            session_factory=session_factory,
            client=fake_tron(latest=50, blocks={49: [], 50: [block]}),
            start_lag=1,
            safe_lag=0,
        ).scan_once()

        client = fake_tron(latest=100, hashes={50: "hash-50"})
        confirmer = Confirmer(session_factory=session_factory, client=client)
        await confirmer.run_once()
        client.hashes[50] = "hash-50-REORGED"
        await confirmer.run_once()
        second = await confirmer.run_once()

        assert second.transactions_reorged == 0
        async with session_factory() as session:
            invoice = await session.get(Invoice, invoice_id)
            # Сумма не должна уйти в минус из-за повторного списания.
            assert invoice.received_raw == 0

    async def test_hash_fetch_failure_is_not_a_reorg(
        self, session_factory, secret_box, fake_tron
    ) -> None:
        """Сбой RPC — не доказательство реорга. Откатывать по нему нельзя."""
        await seed(session_factory, secret_box=secret_box, webhook=True)
        invoice_id, amount_raw, _ = await make_invoice(session_factory, confirmations_required=19)
        block = transfer(amount_raw, block_number=50, block_hash="hash-50")
        await ChainMatcher(
            session_factory=session_factory,
            client=fake_tron(latest=50, blocks={49: [], 50: [block]}),
            start_lag=1,
            safe_lag=0,
        ).scan_once()

        await Confirmer(
            session_factory=session_factory,
            client=fake_tron(latest=100, hashes={50: "hash-50"}),
        ).run_once()

        failing = fake_tron(latest=100, fail_blocks={50}, hashes={50: "hash-50"})
        result = await Confirmer(session_factory=session_factory, client=failing).run_once()

        assert result.transactions_reorged == 0
        async with session_factory() as session:
            invoice = await session.get(Invoice, invoice_id)
            assert invoice.status is InvoiceStatus.PAID


# --- Переносимость абстракции на другую сеть ---------------------------------

BSC_USDT = "0x55d398326f99059ff775485246999027b3197955"
EVM_WALLET = "0x" + "22" * 20
BSC_ASSET = Asset(network="bsc", symbol="USDT", contract=BSC_USDT, decimals=18)


class FakeEvmAdapter:
    """Адаптер EVM: диапазон читается одним запросом, адреса в нижнем регистре."""

    network = "bsc"

    def __init__(
        self,
        *,
        latest: int,
        events: list[TransferEvent] | None = None,
        fail_from_request: int | None = None,
    ) -> None:
        self.latest = latest
        self.events = events or []
        self.fail_from_request = fail_from_request
        self.requests: list[tuple[int, int, set[str]]] = []

    async def latest_block(self) -> int:
        return self.latest

    async def block_hash(self, block_number: int) -> str | None:
        return "0x" + f"{block_number:064x}"

    async def transfers_in_range(
        self, from_block: int, to_block: int, addresses: set[str] | frozenset[str]
    ) -> RangeResult:
        self.requests.append((from_block, to_block, set(addresses)))
        if self.fail_from_request is not None and len(self.requests) >= self.fail_from_request:
            return RangeResult(
                events=[], last_block=from_block - 1, complete=False, error="лимит RPC"
            )
        matched = [
            event
            for event in self.events
            if event.to_address in addresses and from_block <= event.block_number <= to_block
        ]
        return RangeResult(events=matched, last_block=to_block, complete=True)


async def seed_evm(factory, *, cursor_block: int = 99) -> None:
    async with factory() as session:
        merchant = Merchant(telegram_id=900_777, title="BSC бот")
        session.add(merchant)
        await session.flush()
        session.add(
            Wallet(
                merchant_id=merchant.id,
                network="bsc",
                asset="USDT",
                address=EVM_WALLET,
                address_norm=EVM_WALLET,
                mode=WalletMode.AMOUNT,
            )
        )
        session.add(ChainCursor(network="bsc", last_scanned_block=cursor_block))
        await session.commit()


async def make_evm_invoice(factory, *, confirmations_required: int = 15) -> tuple[int, int]:
    async with factory() as session:
        merchant = (
            await session.execute(select(Merchant).where(Merchant.telegram_id == 900_777))
        ).scalars().one()
        wallet = (
            await session.execute(select(Wallet).where(Wallet.network == "bsc"))
        ).scalars().one()
        invoice, _, _ = await create_invoice(
            session,
            merchant=merchant,
            wallet=wallet,
            asset=BSC_ASSET,
            # 10 BSC-USD — это 10 * 10^18, а не 10 * 10^6.
            amount_base_raw=to_raw(Decimal("10"), 18),
            confirmations_required=confirmations_required,
            ttl_seconds=1800,
            tolerance_bps=100,
        )
        await session.commit()
        return invoice.id, invoice.amount_raw


class TestGenericAdapter:
    async def test_matcher_works_with_evm_adapter(self, session_factory) -> None:
        """Матчер не должен знать, Tron это или EVM."""
        await seed_evm(session_factory)
        invoice_id, amount_raw = await make_evm_invoice(session_factory)
        event = TransferEvent(
            network="bsc",
            contract=BSC_USDT,
            from_address="0x" + "11" * 20,
            to_address=EVM_WALLET,
            amount_raw=amount_raw,
            tx_hash="0x" + "ab" * 32,
            log_index=0,
            block_number=120,
            block_hash="0x" + "cd" * 32,
        )
        adapter = FakeEvmAdapter(latest=200, events=[event])
        matcher = ChainMatcher(
            session_factory=session_factory,
            client=adapter,
            start_lag=1,
            safe_lag=1,
            max_blocks_per_pass=2_000,
        )

        result = await matcher.scan_once()

        assert result.network == "bsc"
        assert result.matched == 1
        # Весь диапазон 100..199 прочитан одним запросом — в этом смысл eth_getLogs.
        assert len(adapter.requests) == 1
        assert adapter.requests[0][:2] == (100, 199)
        async with session_factory() as session:
            invoice = await session.get(Invoice, invoice_id)
            assert invoice.received_raw == amount_raw
            assert invoice.status is InvoiceStatus.CONFIRMING
            assert invoice.decimals == 18
            cursor = await session.get(ChainCursor, "bsc")
            assert cursor.last_scanned_block == 199

    async def test_evm_incomplete_range_does_not_advance_cursor(self, session_factory) -> None:
        """Лимит провайдера не должен выглядеть как прочитанный диапазон."""
        await seed_evm(session_factory)
        await make_evm_invoice(session_factory)
        adapter = FakeEvmAdapter(latest=200, fail_from_request=1)
        matcher = ChainMatcher(
            session_factory=session_factory,
            client=adapter,
            start_lag=1,
            safe_lag=1,
            max_blocks_per_pass=2_000,
        )

        result = await matcher.scan_once()

        assert result.stopped_early is True
        assert result.error == "лимит RPC"
        async with session_factory() as session:
            cursor = await session.get(ChainCursor, "bsc")
            assert cursor.last_scanned_block == 99

    async def test_cursors_are_independent_per_network(self, session_factory) -> None:
        """Прогресс по одной сети не должен влиять на другую."""
        await seed(session_factory)  # tron, курсор 49
        await seed_evm(session_factory)  # bsc, курсор 99
        async with session_factory() as session:
            tron = await session.get(ChainCursor, "tron")
            bsc = await session.get(ChainCursor, "bsc")
        assert tron.last_scanned_block == 49
        assert bsc.last_scanned_block == 99


class TestLookbackLimit:
    """Предел, дальше которого курсор не догоняют, а подтягивают к вершине.

    ЗАЧЕМ ЭТО ПОЯВИЛОСЬ. На живом развёртывании курсор Tron стоял на высоте
    17-месячной давности: разрыв 15,3 млн блоков. Матчер исправно догонял его
    порциями по 500 — и догонял бы около 42 часов, всё это время находя платежи
    с задержкой в эти же сутки. Приложение при этом выглядело совершенно
    здоровым: воркеры запущены, сеть отвечает 200, ошибок нет.

    Платить по счёту, истёкшему месяцы назад, всё равно нельзя, поэтому
    сканировать этот период бессмысленно: время уходит, а находок быть
    не может. Курсор подтягивается к вершине, а в лог идёт предупреждение
    с числом пропущенных единиц — пропуск не должен быть молчаливым.
    """

    async def test_far_behind_cursor_is_pulled_to_the_head(
        self, session_factory, fake_tron
    ) -> None:
        await seed(session_factory, cursor_block=10)
        client = fake_tron(latest=1_000_000)
        matcher = ChainMatcher(
            session_factory=session_factory,
            client=client,
            start_lag=1,
            safe_lag=0,
            max_lookback_blocks=1_000,
        )

        result = await matcher.scan_once()

        # Вместо догона с блока 11 чтение началось у вершины.
        assert result.from_block == 999_001
        assert await cursor_of(session_factory) == 999_500, "курсор не подтянулся"
        assert 11 not in client.requested_blocks, "пропущенный период всё-таки читали"

    async def test_cursor_within_the_limit_is_caught_up_as_before(
        self, session_factory, fake_tron
    ) -> None:
        """Отставание меньше предела догоняется обычным порядком."""
        await seed(session_factory, cursor_block=999_500)
        client = fake_tron(latest=1_000_000)
        matcher = ChainMatcher(
            session_factory=session_factory,
            client=client,
            start_lag=1,
            safe_lag=0,
            max_lookback_blocks=1_000,
        )

        result = await matcher.scan_once()

        assert result.from_block == 999_501, "курсор подтянули, хотя разрыв допустим"
        assert result.catch_up is True

    async def test_zero_limit_keeps_the_old_behaviour(
        self, session_factory, fake_tron
    ) -> None:
        """Ноль отключает подтягивание: догоняем любой разрыв, как раньше."""
        await seed(session_factory, cursor_block=10)
        client = fake_tron(latest=1_000_000)
        matcher = ChainMatcher(
            session_factory=session_factory,
            client=client,
            start_lag=1,
            safe_lag=0,
            max_lookback_blocks=0,
        )

        result = await matcher.scan_once()

        assert result.from_block == 11
        # Догон идёт порциями по 500 — то есть курсор далеко от вершины,
        # и подтягивания не произошло.
        assert await cursor_of(session_factory) == 510

    async def test_skip_is_reported_with_the_exact_number(
        self, session_factory, fake_tron, caplog
    ) -> None:
        """О пропуске нельзя молчать: это блоки, которых мы не прочитали."""
        await seed(session_factory, cursor_block=10)
        matcher = ChainMatcher(
            session_factory=session_factory,
            client=fake_tron(latest=1_000_000),
            start_lag=1,
            safe_lag=0,
            max_lookback_blocks=1_000,
        )

        with caplog.at_level("WARNING"):
            await matcher.scan_once()

        with_skip = [record.message for record in caplog.records if "пропущено" in record.message]
        assert with_skip, "о пропуске блоков ничего не сказано"
        assert "998990" in caplog.text, "не названо число пропущенных единиц"

    async def test_unpaid_invoices_are_named_after_the_skip(
        self, session_factory, fake_tron, caplog
    ) -> None:
        """Если в базе висит неоплаченный счёт — о нём надо сказать отдельно.

        Пропуск по истёкшим счетам безобиден, но по живому счёту это потеря
        платежа: мерчант будет ждать денег, которые уже пришли. Отличить
        один случай от другого можно только по базе, и молчать нельзя.
        """
        await seed(session_factory, cursor_block=10)
        await make_invoice(session_factory)
        matcher = ChainMatcher(
            session_factory=session_factory,
            client=fake_tron(latest=1_000_000),
            start_lag=1,
            safe_lag=0,
            max_lookback_blocks=1_000,
        )

        with caplog.at_level("WARNING"):
            await matcher.scan_once()

        assert "неоплаченных счетов" in caplog.text

    async def test_no_invoice_means_no_second_warning(
        self, session_factory, fake_tron, caplog
    ) -> None:
        await seed(session_factory, cursor_block=10)
        matcher = ChainMatcher(
            session_factory=session_factory,
            client=fake_tron(latest=1_000_000),
            start_lag=1,
            safe_lag=0,
            max_lookback_blocks=1_000,
        )

        with caplog.at_level("WARNING"):
            await matcher.scan_once()

        assert "неоплаченных счетов" not in caplog.text
