"""Тесты против настоящего PostgreSQL. Включаются только при заданном DSN.

Все прочие тесты идут на SQLite, поэтому поведение, которое есть только
в PostgreSQL, иначе осталось бы непроверенным: `NUMERIC(38,0)` для больших
сумм, `SKIP LOCKED` в очереди и частичные уникальные индексы с настоящей
изоляцией транзакций.

Запуск:
    $env:INVORA_TEST_POSTGRES_URL="postgresql+asyncpg://user:pass@host:5432/db"
    pytest tests/test_postgres_live.py -q

БЕЗОПАСНОСТЬ: тесты работают в отдельной схеме `invora_test` и удаляют только
её. Схема `public` не трогается никогда, поэтому запускать их можно и против
рабочей базы. Всё равно указывайте отдельную базу, если есть выбор.
"""

from __future__ import annotations

import asyncio
import os
from contextlib import asynccontextmanager
from decimal import Decimal

import pytest
import pytest_asyncio
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from invora.core.money import Asset, to_raw
from invora.core.security import SecretBox
from invora.db.models import (
    DeliveryStatus,
    Invoice,
    InvoiceStatus,
    Merchant,
    Wallet,
    WalletMode,
    WebhookDelivery,
    utcnow,
)
from invora.db.session import init_models
from invora.services.invoices import create_invoice
from invora.services.merchants import add_wallet, get_or_create_merchant
from invora.webhooks.dispatcher import WebhookDispatcher
from invora.workers.delivery import WebhookDeliveryWorker

URL_ENV = "INVORA_TEST_POSTGRES_URL"
#: Отдельная схема: рабочая база не должна пострадать от прогона тестов.
SCHEMA = "invora_test"

USDT_CONTRACT = "TR7NHqjeKQxGTCi8q8ZY4pL8otSzgjLj6t"
EVM_WALLET = "0x" + "22" * 20
BSC_USDT = "0x55d398326f99059ff775485246999027b3197955"
BSC_ASSET = Asset(network="bsc", symbol="USDT", contract=BSC_USDT, decimals=18)
TEN_TOKENS = 10**19


def dsn() -> str | None:
    raw = os.environ.get(URL_ENV, "").strip()
    if not raw:
        return None
    if raw.startswith("postgresql://"):
        return raw.replace("postgresql://", "postgresql+asyncpg://", 1)
    return raw


pytestmark = pytest.mark.skipif(
    dsn() is None,
    reason=f"не задан {URL_ENV}: тесты PostgreSQL пропущены",
)


@asynccontextmanager
async def _schema_engine():
    url = dsn()
    assert url is not None
    admin = create_async_engine(url, isolation_level="AUTOCOMMIT")
    async with admin.connect() as connection:
        await connection.execute(text(f'DROP SCHEMA IF EXISTS "{SCHEMA}" CASCADE'))
        await connection.execute(text(f'CREATE SCHEMA "{SCHEMA}"'))

    engine = create_async_engine(
        url, connect_args={"server_settings": {"search_path": SCHEMA}}
    )
    await init_models(engine)
    try:
        yield engine
    finally:
        await engine.dispose()
        async with admin.connect() as connection:
            await connection.execute(text(f'DROP SCHEMA IF EXISTS "{SCHEMA}" CASCADE'))
        await admin.dispose()


@pytest_asyncio.fixture
async def pg_engine():
    async with _schema_engine() as engine:
        yield engine


@pytest_asyncio.fixture
async def pg_factory(pg_engine):
    return async_sessionmaker(pg_engine, expire_on_commit=False)


@pytest_asyncio.fixture
async def pg_session(pg_factory):
    async with pg_factory() as session:
        yield session


class TestDialect:
    async def test_really_postgresql(self, pg_session) -> None:
        version = await pg_session.scalar(text("SHOW server_version"))
        assert version

    async def test_money_column_type_is_numeric(self, pg_session) -> None:
        """Главная причина этих тестов: на SQLite тип другой."""
        rows = (
            await pg_session.execute(
                text(
                    "SELECT data_type, numeric_precision, numeric_scale "
                    "FROM information_schema.columns "
                    "WHERE table_schema = :schema AND table_name = 'invoices' "
                    "AND column_name = 'amount_raw'"
                ),
                {"schema": SCHEMA},
            )
        ).all()
        assert rows, "колонка amount_raw не найдена"
        data_type, precision, scale = rows[0]
        assert data_type == "numeric"
        assert (precision, scale) == (38, 0)


class TestLargeAmounts:
    async def test_amount_above_bigint_roundtrip(self, pg_session) -> None:
        merchant, _ = await get_or_create_merchant(pg_session, 900_001, title="PG")
        wallet = await add_wallet(
            pg_session,
            merchant,
            network="bsc",
            asset_symbol="USDT",
            address=EVM_WALLET,
        )
        invoice, _, _ = await create_invoice(
            pg_session,
            merchant=merchant,
            wallet=wallet,
            asset=BSC_ASSET,
            amount_base_raw=TEN_TOKENS,
            confirmations_required=15,
            ttl_seconds=1800,
            tolerance_bps=100,
        )
        await pg_session.commit()
        await pg_session.refresh(invoice)

        assert invoice.amount_base_raw == TEN_TOKENS
        assert invoice.amount_raw > TEN_TOKENS

    async def test_two_large_values_stay_distinct(self, pg_session) -> None:
        merchant, _ = await get_or_create_merchant(pg_session, 900_002, title="PG")
        wallet = await add_wallet(
            pg_session,
            merchant,
            network="bsc",
            asset_symbol="USDT",
            address=EVM_WALLET,
        )
        first, _, _ = await create_invoice(
            pg_session,
            merchant=merchant,
            wallet=wallet,
            asset=BSC_ASSET,
            amount_base_raw=TEN_TOKENS,
            confirmations_required=15,
            ttl_seconds=1800,
            tolerance_bps=100,
        )
        second, _, _ = await create_invoice(
            pg_session,
            merchant=merchant,
            wallet=wallet,
            asset=BSC_ASSET,
            amount_base_raw=TEN_TOKENS + 1,
            confirmations_required=15,
            ttl_seconds=1800,
            tolerance_bps=100,
        )
        await pg_session.commit()
        await pg_session.refresh(first)
        await pg_session.refresh(second)

        assert first.amount_base_raw == TEN_TOKENS
        assert second.amount_base_raw == TEN_TOKENS + 1

    async def test_exact_arithmetic_survives_readback(self, pg_session) -> None:
        merchant, _ = await get_or_create_merchant(pg_session, 900_003, title="PG")
        wallet = await add_wallet(
            pg_session,
            merchant,
            network="tron",
            asset_symbol="USDT",
            address=USDT_CONTRACT,
        )
        tron = Asset(network="tron", symbol="USDT", contract=USDT_CONTRACT, decimals=6)
        invoice, _, _ = await create_invoice(
            pg_session,
            merchant=merchant,
            wallet=wallet,
            asset=tron,
            amount_base_raw=to_raw(Decimal("10"), 6),
            confirmations_required=19,
            ttl_seconds=1800,
            tolerance_bps=100,
        )
        await pg_session.commit()
        await pg_session.refresh(invoice)

        assert invoice.amount_base_raw == 10_000_000
        assert invoice.amount_raw - invoice.amount_base_raw == invoice.tail


class TestPartialIndexes:
    async def _seed(self, session) -> tuple[Merchant, Wallet]:
        merchant, _ = await get_or_create_merchant(session, 900_010, title="PG")
        wallet = await add_wallet(
            session, merchant, network="tron", asset_symbol="USDT", address=USDT_CONTRACT
        )
        return merchant, wallet

    async def test_active_duplicate_is_blocked(self, pg_session) -> None:
        merchant, wallet = await self._seed(pg_session)
        first, _, _ = await create_invoice(
            pg_session,
            merchant=merchant,
            wallet=wallet,
            asset=Asset(network="tron", symbol="USDT", contract=USDT_CONTRACT, decimals=6),
            amount_base_raw=10_000_000,
            confirmations_required=19,
            ttl_seconds=1800,
            tolerance_bps=100,
        )
        await pg_session.commit()

        duplicate = Invoice(
            merchant_id=merchant.id,
            wallet_id=wallet.id,
            network="tron",
            asset="USDT",
            contract=USDT_CONTRACT,
            decimals=6,
            amount_raw=first.amount_raw,
            amount_base_raw=first.amount_base_raw,
            tail=first.tail,
            status=InvoiceStatus.PENDING,
            tolerance_bps=100,
            confirmations_required=19,
            expires_at=first.expires_at,
        )
        pg_session.add(duplicate)
        with pytest.raises(IntegrityError):
            await pg_session.flush()
        await pg_session.rollback()

    async def test_inactive_duplicate_is_allowed(self, pg_session) -> None:
        """Частичный индекс: занятой считается только активная сумма.

        Проверяется прямой вставкой той же суммы, а не вторым `create_invoice`:
        тот подобрал бы свободный хвост, и тест не проверил бы ничего.
        """
        merchant, wallet = await self._seed(pg_session)
        asset = Asset(network="tron", symbol="USDT", contract=USDT_CONTRACT, decimals=6)
        first, _, _ = await create_invoice(
            pg_session,
            merchant=merchant,
            wallet=wallet,
            asset=asset,
            amount_base_raw=10_000_000,
            confirmations_required=19,
            ttl_seconds=1800,
            tolerance_bps=100,
        )
        first.status = InvoiceStatus.EXPIRED
        await pg_session.flush()

        duplicate = Invoice(
            merchant_id=merchant.id,
            wallet_id=wallet.id,
            network="tron",
            asset="USDT",
            contract=USDT_CONTRACT,
            decimals=6,
            amount_raw=first.amount_raw,
            amount_base_raw=first.amount_base_raw,
            tail=first.tail,
            status=InvoiceStatus.PENDING,
            tolerance_bps=100,
            confirmations_required=19,
            expires_at=first.expires_at,
        )
        pg_session.add(duplicate)
        await pg_session.flush()  # именно здесь раньше падало бы
        await pg_session.commit()

        assert duplicate.id is not None
        assert duplicate.amount_raw == first.amount_raw


class TestSkipLocked:
    """`SKIP LOCKED` есть только в PostgreSQL — на SQLite этой ветки нет."""

    async def _seed_delivery(self, factory) -> None:
        async with factory() as session:
            merchant = Merchant(telegram_id=900_020, title="PG", webhook_url="https://x.test/h")
            session.add(merchant)
            await session.flush()
            session.add(
                WebhookDelivery(
                    merchant_id=merchant.id,
                    event_type="payment.confirmed",
                    url="https://x.test/h",
                    payload={"invoice_id": "x"},
                    status=DeliveryStatus.PENDING,
                    attempt=0,
                    next_attempt_at=utcnow(),
                )
            )
            await session.commit()

    def _worker(self, factory) -> WebhookDeliveryWorker:
        return WebhookDeliveryWorker(
            session_factory=factory,
            dispatcher=WebhookDispatcher(max_attempts=1),
            secret_box=SecretBox(SecretBox.generate_key()),
        )

    async def test_second_worker_does_not_block(self, pg_factory) -> None:
        """Занятая строка пропускается, а не ждёт освобождения.

        Без SKIP LOCKED второй воркер встал бы в ожидание блокировки, и очередь
        встала бы целиком при одном медленном получателе.
        """
        await self._seed_delivery(pg_factory)
        worker = self._worker(pg_factory)

        async with pg_factory() as holder:
            first = await worker.claim(holder, utcnow(), 10)
            assert len(first) == 1

            async with pg_factory() as other:
                second = await asyncio.wait_for(
                    worker.claim(other, utcnow(), 10), timeout=5
                )
                assert second == []
            await holder.commit()

    async def test_row_is_available_after_commit(self, pg_factory) -> None:
        await self._seed_delivery(pg_factory)
        worker = self._worker(pg_factory)

        async with pg_factory() as holder:
            first = await worker.claim(holder, utcnow(), 10)
            assert len(first) == 1
            await holder.rollback()  # аренда отменена

        async with pg_factory() as other:
            again = await worker.claim(other, utcnow(), 10)
            assert len(again) == 1
            await other.rollback()

    async def test_lease_prevents_double_claim_after_commit(self, pg_factory) -> None:
        await self._seed_delivery(pg_factory)
        worker = self._worker(pg_factory)

        async with pg_factory() as session:
            assert len(await worker.claim(session, utcnow(), 10)) == 1
            await session.commit()

        async with pg_factory() as session:
            # Аренда сдвинула срок вперёд, поэтому строка занята.
            assert await worker.claim(session, utcnow(), 10) == []

    async def test_dialect_branch_is_actually_used(self, pg_session) -> None:
        """Проверка, что ветка с SKIP LOCKED действительно выбрана."""
        from invora.workers.delivery import dialect_name

        assert dialect_name(pg_session) == "postgresql"
