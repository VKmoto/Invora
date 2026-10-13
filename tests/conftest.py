"""Общие фикстуры тестов: изолированная in-memory БД на каждый тест."""

from __future__ import annotations

import secrets
from collections.abc import AsyncIterator, Callable

import pytest
import pytest_asyncio

from invora.chains.base import TransferEvent
from invora.core.money import Asset
from invora.db.models import Merchant, Wallet, WalletMode
from invora.db.session import build_engine, build_session_factory, init_models

# Канонический контракт USDT TRC20 — одновременно валидный адрес Tron.
USDT_CONTRACT = "TR7NHqjeKQxGTCi8q8ZY4pL8otSzgjLj6t"
PAYER_ADDRESS = "TXFBqBbqJommqZf7BV8NNYzePh97UmJodJ"


@pytest.fixture
def usdt() -> Asset:
    return Asset(network="tron", symbol="USDT", contract=USDT_CONTRACT, decimals=6)


@pytest_asyncio.fixture
async def engine():
    """In-memory SQLite. StaticPool внутри build_engine обязателен: без него
    каждое соединение получило бы собственную пустую базу."""
    instance = build_engine("sqlite+aiosqlite:///:memory:")
    await init_models(instance)
    try:
        yield instance
    finally:
        await instance.dispose()


@pytest_asyncio.fixture
async def session(engine) -> AsyncIterator:
    factory = build_session_factory(engine)
    async with factory() as active:
        yield active


@pytest_asyncio.fixture
async def merchant(session) -> Merchant:
    instance = Merchant(telegram_id=100_500, title="Тестовый бот")
    session.add(instance)
    await session.flush()
    return instance


@pytest_asyncio.fixture
async def wallet(session, merchant) -> Wallet:
    instance = Wallet(
        merchant_id=merchant.id,
        network="tron",
        asset="USDT",
        address=USDT_CONTRACT,
        address_norm=USDT_CONTRACT,
        mode=WalletMode.AMOUNT,
    )
    session.add(instance)
    await session.flush()
    return instance


@pytest.fixture
def make_transfer() -> Callable[..., TransferEvent]:
    def _make(
        amount_raw: int,
        *,
        to_address: str = USDT_CONTRACT,
        contract: str = USDT_CONTRACT,
        tx_hash: str | None = None,
        log_index: int = 0,
        block_number: int = 100,
    ) -> TransferEvent:
        return TransferEvent(
            network="tron",
            contract=contract,
            from_address=PAYER_ADDRESS,
            to_address=to_address,
            amount_raw=amount_raw,
            tx_hash=tx_hash or secrets.token_hex(32),
            log_index=log_index,
            block_number=block_number,
        )

    return _make
