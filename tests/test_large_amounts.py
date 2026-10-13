"""Суммы 18-значных активов не влезают в 64-битное целое.

10 BSC-USD — это 10^19, а предел знакового 64-битного целого — 9.22·10^18.
На `BIGINT` это упало бы с переполнением на PostgreSQL, а SQLite перевёл бы
значение в REAL и потерял точность молча — то есть деньги поехали бы без
единой ошибки в логах. Эти тесты закрепляют, что денежный тип выдерживает
такие величины на обоих диалектах.

Перечитывание делается через `session.refresh`: он гарантированно идёт в БД
и прогоняет значение через обработчик типа.
"""

from __future__ import annotations

from decimal import Decimal

from sqlalchemy import select

from invora.chains.base import TransferEvent
from invora.core.money import Asset, format_raw, to_raw
from invora.db.models import Invoice, InvoiceStatus, Transaction
from invora.services.invoices import active_amounts, create_invoice
from invora.services.matching import record_transfer
from invora.services.merchants import add_wallet, get_or_create_merchant

BSC_USDT = "0x55d398326f99059ff775485246999027b3197955"
EVM_WALLET = "0x" + "22" * 20
BSC_ASSET = Asset(network="bsc", symbol="USDT", contract=BSC_USDT, decimals=18)

#: Первое значение, которое BIGINT уже не вмещает.
ABOVE_BIGINT = 2**63
TEN_TOKENS = 10**19


async def seed_bsc(session):
    merchant, _ = await get_or_create_merchant(session, 700_001, title="BSC")
    wallet = await add_wallet(
        session,
        merchant,
        network="bsc",
        asset_symbol="USDT",
        address=EVM_WALLET,
    )
    return merchant, wallet


async def make_bsc_invoice(session, merchant, wallet, base_raw: int) -> Invoice:
    invoice, _, _ = await create_invoice(
        session,
        merchant=merchant,
        wallet=wallet,
        asset=BSC_ASSET,
        amount_base_raw=base_raw,
        confirmations_required=15,
        ttl_seconds=1800,
        tolerance_bps=100,
    )
    return invoice


class TestStorage:
    async def test_amount_above_bigint_survives_roundtrip(self, session) -> None:
        merchant, wallet = await seed_bsc(session)
        invoice = await make_bsc_invoice(session, merchant, wallet, ABOVE_BIGINT)
        await session.commit()

        await session.refresh(invoice)

        assert invoice.amount_base_raw == ABOVE_BIGINT
        assert invoice.amount_raw > ABOVE_BIGINT
        assert isinstance(invoice.amount_base_raw, int)

    async def test_ten_tokens_roundtrip(self, session) -> None:
        merchant, wallet = await seed_bsc(session)
        invoice = await make_bsc_invoice(session, merchant, wallet, TEN_TOKENS)
        await session.commit()
        await session.refresh(invoice)

        assert invoice.amount_base_raw == TEN_TOKENS
        assert format_raw(invoice.amount_base_raw, 18) == "10.000000000000000000"

    async def test_nearby_large_values_stay_distinct(self, session) -> None:
        """Потеря точности выглядела бы как склейка двух близких сумм."""
        merchant, wallet = await seed_bsc(session)
        first = await make_bsc_invoice(session, merchant, wallet, TEN_TOKENS)
        second = await make_bsc_invoice(session, merchant, wallet, TEN_TOKENS + 1)
        await session.commit()
        await session.refresh(first)
        await session.refresh(second)

        assert first.amount_base_raw == TEN_TOKENS
        assert second.amount_base_raw == TEN_TOKENS + 1
        assert first.amount_base_raw != second.amount_base_raw

    async def test_bigint_boundary_value_is_stored_exactly(self, session) -> None:
        """Младшие разряды 2^63 — там и проявилось бы округление до double."""
        merchant, wallet = await seed_bsc(session)
        invoice = await make_bsc_invoice(session, merchant, wallet, ABOVE_BIGINT)
        await session.commit()
        await session.refresh(invoice)

        assert str(invoice.amount_base_raw).endswith("854775808")
        assert invoice.amount_base_raw == ABOVE_BIGINT

    async def test_equality_lookup_works_on_large_values(self, session) -> None:
        """Частичный уникальный индекс по сумме должен работать и на строке."""
        merchant, wallet = await seed_bsc(session)
        invoice = await make_bsc_invoice(session, merchant, wallet, TEN_TOKENS)
        await session.commit()

        taken = await active_amounts(session, wallet.id)
        assert invoice.amount_raw in taken
        assert TEN_TOKENS not in taken  # хвост сдвинул сумму

    async def test_conflicting_large_amount_is_rejected(self, session) -> None:
        """Уникальность активной суммы не должна ломаться на больших значениях."""
        from sqlalchemy.exc import IntegrityError

        merchant, wallet = await seed_bsc(session)
        first = await make_bsc_invoice(session, merchant, wallet, TEN_TOKENS)
        await session.commit()

        duplicate = Invoice(
            merchant_id=merchant.id,
            wallet_id=wallet.id,
            network="bsc",
            asset="USDT",
            contract=BSC_USDT,
            decimals=18,
            amount_raw=first.amount_raw,
            amount_base_raw=first.amount_base_raw,
            tail=first.tail,
            status=InvoiceStatus.PENDING,
            tolerance_bps=100,
            confirmations_required=15,
            expires_at=first.expires_at,
        )
        session.add(duplicate)
        try:
            await session.flush()
        except IntegrityError:
            return
        raise AssertionError("уникальность активной суммы не сработала на большой сумме")


class TestMatchingWithLargeAmounts:
    async def test_transfer_of_large_amount_closes_invoice(self, session) -> None:
        merchant, wallet = await seed_bsc(session)
        invoice = await make_bsc_invoice(session, merchant, wallet, TEN_TOKENS)
        await session.commit()
        await session.refresh(invoice)

        event = TransferEvent(
            network="bsc",
            contract=BSC_USDT,
            from_address="0x" + "11" * 20,
            to_address=EVM_WALLET,
            amount_raw=invoice.amount_raw,
            tx_hash="0x" + "ab" * 32,
            log_index=0,
            block_number=500,
        )
        outcome = await record_transfer(
            session, wallet=wallet, event=event, expected_contract=BSC_USDT
        )
        await session.commit()
        await session.refresh(invoice)

        assert outcome.kind.value == "matched"
        assert invoice.received_raw == invoice.amount_raw
        assert invoice.status is InvoiceStatus.CONFIRMING

        tx = (await session.execute(select(Transaction))).scalars().one()
        assert tx.amount_raw == invoice.amount_raw

    async def test_decimals_conversion_for_eighteen_digit_asset(self) -> None:
        assert to_raw(Decimal("10"), 18) == TEN_TOKENS
        assert format_raw(TEN_TOKENS, 18) == "10.000000000000000000"
        # Та же сумма у 6-значного актива выглядит иначе — путать нельзя.
        assert to_raw(Decimal("10"), 6) == 10_000_000
