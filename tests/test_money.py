"""Денежная логика: десятичные, хвосты, допуски.

Это самый дорогой класс ошибок в платёжной системе, поэтому проверяется плотно.
"""

from __future__ import annotations

from decimal import Decimal

import pytest

from invora.core.money import (
    MoneyError,
    allocate_unique_amount,
    classify_payment,
    covers_invoice,
    format_raw,
    from_raw,
    tail_capacity,
    tail_candidates,
    tail_unit,
    to_raw,
)


class TestDecimals:
    def test_usdt_trc20_six_decimals(self) -> None:
        assert to_raw(Decimal("10"), 6) == 10_000_000
        assert to_raw(Decimal("10.004271"), 6) == 10_004_271

    def test_bsc_usd_has_eighteen_decimals(self) -> None:
        # Классическая ловушка: у BSC-USD 18 знаков, а не 6 как у TRC20.
        assert to_raw(Decimal("10"), 18) == 10 * 10**18
        assert tail_unit(18) == 10**12

    def test_conversion_rounds_down(self) -> None:
        # Нельзя требовать от плательщика точность выше точности токена.
        assert to_raw(Decimal("10.9999999"), 6) == to_raw(Decimal("10.999999"), 6) == 10_999_999

    def test_zero_decimals(self) -> None:
        assert to_raw(Decimal("7"), 0) == 7
        assert tail_capacity(0) == 0  # хвост невозможен, нужен HD-режим

    def test_negative_amount_rejected(self) -> None:
        with pytest.raises(MoneyError):
            to_raw(Decimal("-1"), 6)

    def test_negative_decimals_rejected(self) -> None:
        with pytest.raises(MoneyError):
            to_raw(Decimal("1"), -1)

    def test_roundtrip(self) -> None:
        assert from_raw(to_raw(Decimal("123.456789"), 6), 6) == Decimal("123.456789")

    def test_format_is_fixed_precision(self) -> None:
        assert format_raw(10_004_271, 6) == "10.004271"
        assert format_raw(10_000_000, 6) == "10.000000"


class TestTail:
    def test_capacity_matches_documented_range(self) -> None:
        assert tail_capacity(6) == 9999
        assert tail_capacity(18) == 9999

    def test_candidates_are_a_full_permutation(self) -> None:
        candidates = tail_candidates("invoice-1", 6)
        assert len(candidates) == 9999
        assert len(set(candidates)) == 9999  # без повторов, иначе поиск зациклится

    def test_candidates_are_deterministic(self) -> None:
        assert tail_candidates("abc", 6) == tail_candidates("abc", 6)

    def test_neighbouring_invoices_do_not_collide_on_start(self) -> None:
        starts = {tail_candidates(f"inv-{i}", 6)[0] for i in range(50)}
        assert len(starts) > 40

    def test_no_tail_for_coarse_asset(self) -> None:
        assert tail_candidates("x", 0) == []


class TestAllocateUniqueAmount:
    def test_tail_is_small(self) -> None:
        base = to_raw(Decimal("10"), 6)
        amount, tail = allocate_unique_amount(base, 6, set(), "invoice-1")
        assert 1 <= tail <= 9999
        assert amount == base + tail
        assert amount - base < 10_000  # отклонение меньше 0.01 USDT

    def test_tail_is_determined_by_key(self) -> None:
        base = to_raw(Decimal("10"), 6)
        assert allocate_unique_amount(base, 6, set(), "k") == allocate_unique_amount(
            base, 6, set(), "k"
        )

    def test_taken_amount_is_skipped(self) -> None:
        base = to_raw(Decimal("10"), 6)
        first, tail_first = allocate_unique_amount(base, 6, set(), "invoice-1")
        second, tail_second = allocate_unique_amount(base, 6, {first}, "invoice-1")
        assert first != second
        assert tail_first != tail_second

    def test_raises_when_capacity_exhausted(self) -> None:
        base = to_raw(Decimal("10"), 6)
        taken = {base + tail for tail in range(1, 10000)}
        with pytest.raises(MoneyError, match="свободных хвостов нет"):
            allocate_unique_amount(base, 6, taken, "invoice-1")

    def test_raises_for_coarse_asset(self) -> None:
        with pytest.raises(MoneyError, match="HD"):
            allocate_unique_amount(10, 0, set(), "invoice-1")

    def test_rejects_non_positive_base(self) -> None:
        with pytest.raises(MoneyError):
            allocate_unique_amount(0, 6, set(), "invoice-1")

    def test_eighteen_decimals_tail_lands_in_sixth_decimal(self) -> None:
        base = to_raw(Decimal("10"), 18)
        amount, _ = allocate_unique_amount(base, 18, set(), "inv-18")
        assert (amount - base) % (10**12) == 0


class TestTolerance:
    def test_floor_calculation(self) -> None:
        expected = to_raw(Decimal("10"), 6)
        assert covers_invoice(to_raw(Decimal("9.95"), 6), expected, 100) is True
        assert covers_invoice(to_raw(Decimal("9.5"), 6), expected, 100) is False

    def test_overpayment_always_covers(self) -> None:
        expected = to_raw(Decimal("10"), 6)
        assert covers_invoice(to_raw(Decimal("1000"), 6), expected, 0) is True

    def test_invalid_bps(self) -> None:
        with pytest.raises(MoneyError):
            covers_invoice(1, 1, -1)
        with pytest.raises(MoneyError):
            covers_invoice(1, 1, 10_001)

    @pytest.mark.parametrize(
        ("received", "expected_kind"),
        [
            ("10", "paid"),
            ("11", "overpaid"),
            ("9.95", "paid"),
            ("5", "partial"),
        ],
    )
    def test_classify(self, received: str, expected_kind: str) -> None:
        expected = to_raw(Decimal("10"), 6)
        assert classify_payment(to_raw(Decimal(received), 6), expected, 100) == expected_kind

    def test_classify_zero(self) -> None:
        assert classify_payment(0, to_raw(Decimal("10"), 6), 100) == "none"
