"""Tron: нормализация адресов и разбор TRC20-логов.

Ошибки здесь стоят дороже всего: неверная нормализация теряет платежи,
а неполная проверка логов пропускает фейковые токены и закрывает инвойсы
по упавшим транзакциям.
"""

from __future__ import annotations

import asyncio

import pytest

from invora.chains.base import ChainError, TransferEvent, UnsupportedAddress
from invora.chains.tron import (
    TRC20_TRANSFER_TOPIC,
    TronClient,
    address_from_topic,
    b58check_decode,
    b58check_encode,
    b58decode,
    b58encode,
    decode_trc20_transfer,
    normalize_address,
    parse_block_transaction_infos,
)

# Канонический контракт USDT TRC20 — заодно эталон корректного адреса Tron.
USDT = "TR7NHqjeKQxGTCi8q8ZY4pL8otSzgjLj6t"
OTHER = "TXFBqBbqJommqZf7BV8NNYzePh97UmJodJ"


def topic_for(address: str) -> str:
    """32-байтовый topic с адресом Tron, выровненным влево."""
    payload = b58check_decode(normalize_address(address))
    return "00" * 12 + payload[1:].hex()


def amount_data(amount_raw: int) -> str:
    return f"{amount_raw:064x}"


def make_log(to_address: str, amount_raw: int, contract: str = USDT) -> dict:
    return {
        "address": contract,
        "topics": [TRC20_TRANSFER_TOPIC, topic_for(OTHER), topic_for(to_address)],
        "data": amount_data(amount_raw),
    }


class TestBase58:
    def test_encode_decode_roundtrip(self) -> None:
        for payload in (b"\x00", b"\x00\x00\x01", b"\xff" * 20, b"hello world"):
            assert b58decode(b58encode(payload)) == payload

    def test_leading_zeros_preserved(self) -> None:
        assert b58encode(b"\x00\x00\x01").startswith("11")

    def test_invalid_character_rejected(self) -> None:
        with pytest.raises(UnsupportedAddress):
            b58decode("0OIl")  # эти символы в base58 не входят

    def test_checksum_roundtrip(self) -> None:
        payload = b58check_decode(USDT)
        assert b58check_encode(payload) == USDT

    def test_broken_checksum_rejected(self) -> None:
        with pytest.raises(UnsupportedAddress, match="контрольная сумма"):
            b58check_decode(USDT[:-1] + ("2" if USDT[-1] != "2" else "3"))

    def test_short_input_rejected(self) -> None:
        with pytest.raises(UnsupportedAddress, match="короткий"):
            b58check_decode("abc")


class TestNormalizeAddress:
    def test_canonical_form_is_stable(self) -> None:
        assert normalize_address(USDT) == USDT

    def test_hex_form_converts_to_base58(self) -> None:
        # Ходовая причина "потерянных" платежей: адрес то в 41-hex, то в base58.
        payload = b58check_decode(USDT)
        assert normalize_address(payload.hex()) == USDT
        assert normalize_address("0x" + payload.hex()) == USDT
        assert normalize_address(payload.hex().upper()) == USDT

    def test_whitespace_is_tolerated(self) -> None:
        assert normalize_address(f"  {USDT}  ") == USDT

    def test_hex_without_tron_prefix_rejected(self) -> None:
        payload = b58check_decode(USDT)
        with pytest.raises(UnsupportedAddress, match="41"):
            normalize_address("00" + payload.hex()[2:])

    @pytest.mark.parametrize("bad", ["", "   ", "T123", "not-an-address", "0x1234"])
    def test_garbage_rejected(self, bad: str) -> None:
        with pytest.raises(UnsupportedAddress):
            normalize_address(bad)

    def test_non_string_rejected(self) -> None:
        with pytest.raises(UnsupportedAddress):
            normalize_address(None)  # type: ignore[arg-type]


class TestAddressFromTopic:
    def test_roundtrip(self) -> None:
        assert address_from_topic(topic_for(USDT)) == USDT

    def test_wrong_topic_length_rejected(self) -> None:
        with pytest.raises(UnsupportedAddress, match="32 байта"):
            address_from_topic("00" * 20)

    def test_0x_prefix_tolerated(self) -> None:
        assert address_from_topic("0x" + topic_for(USDT)) == USDT


class TestDecodeTransfer:
    def test_valid_transfer(self) -> None:
        event = decode_trc20_transfer(
            make_log(USDT, 10_004_271), block_number=100, tx_hash="ab" * 32, log_index=3
        )
        assert event is not None
        assert event.to_address == USDT
        assert event.from_address == normalize_address(OTHER)
        assert event.amount_raw == 10_004_271
        assert event.contract == USDT
        assert event.block_number == 100
        assert event.log_index == 3
        assert event.dedup_key == ("ab" * 32, 3)

    def test_non_transfer_event_ignored(self) -> None:
        log = make_log(USDT, 100)
        log["topics"][0] = "aa" * 32  # Approval, а не Transfer
        assert decode_trc20_transfer(log, block_number=1, tx_hash="t", log_index=0) is None

    def test_too_few_topics_ignored(self) -> None:
        log = {"address": USDT, "topics": [TRC20_TRANSFER_TOPIC], "data": amount_data(1)}
        assert decode_trc20_transfer(log, block_number=1, tx_hash="t", log_index=0) is None

    def test_missing_data_ignored(self) -> None:
        log = {"address": USDT, "topics": [TRC20_TRANSFER_TOPIC, topic_for(OTHER), topic_for(USDT)]}
        assert decode_trc20_transfer(log, block_number=1, tx_hash="t", log_index=0) is None

    def test_zero_amount_ignored(self) -> None:
        # Перевод на 0 не должен закрывать инвойс.
        log = make_log(USDT, 0)
        assert decode_trc20_transfer(log, block_number=1, tx_hash="t", log_index=0) is None

    def test_malformed_data_ignored(self) -> None:
        log = make_log(USDT, 100)
        log["data"] = "zzzz"
        assert decode_trc20_transfer(log, block_number=1, tx_hash="t", log_index=0) is None

    def test_malformed_topic_ignored(self) -> None:
        log = make_log(USDT, 100)
        log["topics"][2] = "00"
        assert decode_trc20_transfer(log, block_number=1, tx_hash="t", log_index=0) is None

    def test_unparseable_contract_ignored(self) -> None:
        log = make_log(USDT, 100, contract="не-адрес")
        assert decode_trc20_transfer(log, block_number=1, tx_hash="t", log_index=0) is None

    def test_0x_prefixed_data_tolerated(self) -> None:
        log = make_log(USDT, 555)
        log["data"] = "0x" + log["data"]
        event = decode_trc20_transfer(log, block_number=1, tx_hash="t", log_index=0)
        assert event is not None
        assert event.amount_raw == 555


class TestParseBlock:
    def test_extracts_and_indexes_logs(self) -> None:
        infos = [
            {
                "id": "tx1",
                "receipt": {"result": "SUCCESS"},
                "log": [make_log(USDT, 100), make_log(OTHER, 200)],
            }
        ]
        events = parse_block_transaction_infos(infos, block_number=5)
        assert [event.amount_raw for event in events] == [100, 200]
        assert [event.log_index for event in events] == [0, 1]
        assert {event.block_number for event in events} == {5}

    def test_failed_transaction_skipped(self) -> None:
        # Упавшая транзакция не должна закрывать инвойс.
        infos = [
            {
                "id": "tx1",
                "receipt": {"result": "OUT_OF_ENERGY"},
                "log": [make_log(USDT, 100)],
            }
        ]
        assert parse_block_transaction_infos(infos, block_number=5) == []

    def test_missing_receipt_is_tolerated(self) -> None:
        infos = [{"id": "tx1", "log": [make_log(USDT, 100)]}]
        assert len(parse_block_transaction_infos(infos, block_number=5)) == 1

    def test_transaction_without_id_skipped(self) -> None:
        infos = [{"receipt": {"result": "SUCCESS"}, "log": [make_log(USDT, 100)]}]
        assert parse_block_transaction_infos(infos, block_number=5) == []

    def test_empty_and_none_input(self) -> None:
        assert parse_block_transaction_infos([], block_number=1) == []
        assert parse_block_transaction_infos(None, block_number=1) == []  # type: ignore[arg-type]

    def test_junk_logs_do_not_break_parsing(self) -> None:
        infos = [
            {
                "id": "tx1",
                "receipt": {"result": "SUCCESS"},
                "log": [
                    {"topics": [], "data": ""},
                    {"topics": [TRC20_TRANSFER_TOPIC, "bad", "bad"], "data": "00"},
                    make_log(USDT, 777),
                ],
            }
        ]
        events = parse_block_transaction_infos(infos, block_number=5)
        assert [event.amount_raw for event in events] == [777]
        assert events[0].log_index == 2  # индекс сохраняется даже при пропуске мусора
