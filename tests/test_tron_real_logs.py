"""Регрессия на настоящих логах Tron mainnet.

Фикстура снята с живого узла (блок 87084574, 5 переводов USDT). Она нужна
потому, что синтетические логи **не знали реального формата**: узел отдаёт
адрес контракта как 20 байт без префикса `41` —

    a614f803b6fd780986a42c78ec9c7f77e6ded13c

а не `41a614f803…` и не base58 `TR7NHqjeKQxGTCi8q8ZY4pL8otSzgjLj6t`.
Нормализатор такой адрес отвергал, каждый перевод молча отбрасывался, и в
проде не нашёлся бы **ни один** платёж: инвойсы создавались бы, деньги
приходили, а сервис сообщал бы, что платежей нет.

Тест держит формат зафиксированным: если провайдер его изменит, сломается
тест, а не прод.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path

import pytest

from invora.chains.base import UnsupportedAddress
from invora.chains.tron import (
    _warn_address_format,
    decode_trc20_transfer,
    normalize_address,
    parse_block_transaction_infos,
    reset_address_format_warning,
)
from invora.core.assets import get_asset

FIXTURE = Path(__file__).parent / "fixtures" / "tron_mainnet_usdt.json"

#: Канонический контракт USDT TRC20.
USDT = get_asset("tron", "USDT")
USDT_HEX_BODY = "a614f803b6fd780986a42c78ec9c7f77e6ded13c"
#: Тот же адрес, но как его отдаёт TronGrid REST: 20 байт с префиксом 41.
USDT_HEX_PREFIXED = "41" + USDT_HEX_BODY


@pytest.fixture(scope="module")
def captured() -> dict:
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def events(captured: dict):
    return parse_block_transaction_infos(
        captured["transactions"],
        block_number=captured["block_number"],
        block_hash=captured["block_hash"],
    )


class TestFixtureFormat:
    """Фикстура должна оставаться настоящей, иначе тест теряет смысл."""

    def test_captured_from_mainnet(self, captured: dict) -> None:
        assert captured["captured_from"] == "mainnet"
        assert captured["block_number"] > 0

    def test_address_in_logs_has_no_41_prefix(self, captured: dict) -> None:
        """Именно этот формат и сломал разбор. Он должен быть в фикстуре."""
        addresses = {
            log["address"]
            for info in captured["transactions"]
            for log in info.get("log") or []
        }
        assert USDT_HEX_BODY in addresses
        for address in addresses:
            assert not address.startswith("0x")
            assert len(address) == 40, "адрес в логе — 20 байт без префикса 41"

    def test_topics_have_no_0x_prefix(self, captured: dict) -> None:
        for info in captured["transactions"]:
            for log in info.get("log") or []:
                for topic in log.get("topics") or []:
                    assert not topic.startswith("0x")

    def test_receipts_are_successful(self, captured: dict) -> None:
        for info in captured["transactions"]:
            assert info["receipt"]["result"] == "SUCCESS"


class TestDecoding:
    def test_all_expected_transfers_decoded(self, captured: dict, events) -> None:
        assert len(events) == len(captured["expected"])

    def test_decoded_values_match_capture(self, captured: dict, events) -> None:
        got = {
            (event.tx_hash, event.log_index): event for event in events
        }
        for expected in captured["expected"]:
            event = got.get((expected["tx_hash"], expected["log_index"]))
            assert event is not None, f"перевод {expected['tx_hash'][:12]}… не разобран"
            assert event.contract == expected["contract"]
            assert event.from_address == expected["from_address"]
            assert event.to_address == expected["to_address"]
            assert str(event.amount_raw) == expected["amount_raw"]

    def test_contract_is_canonical_usdt(self, events) -> None:
        assert {event.contract for event in events} == {USDT.contract}

    def test_amounts_match_raw_log_data(self, captured: dict, events) -> None:
        """Сумма берётся из `data`, а не из ожидания в фикстуре."""
        raw = {}
        for info in captured["transactions"]:
            for index, log in enumerate(info.get("log") or []):
                raw[(info["id"], index)] = int(log["data"], 16)
        for event in events:
            assert event.amount_raw == raw[(event.tx_hash, event.log_index)]

    def test_addresses_are_base58(self, events) -> None:
        for event in events:
            for address in (event.from_address, event.to_address, event.contract):
                assert address.startswith("T")
                assert len(address) == 34

    def test_block_metadata_is_attached(self, captured: dict, events) -> None:
        for event in events:
            assert event.block_number == captured["block_number"]
            assert event.block_hash == captured["block_hash"]

    def test_dedup_keys_are_unique(self, events) -> None:
        keys = [event.dedup_key for event in events]
        assert len(set(keys)) == len(keys)

    def test_network_is_logical_name(self, events) -> None:
        """В базе сеть всегда "tron", независимо от mainnet/nile."""
        assert {event.network for event in events} == {"tron"}


class TestAddressFormats:
    @pytest.mark.parametrize(
        "form",
        [
            USDT_HEX_BODY,  # как отдаёт узел: 20 байт без префикса
            USDT_HEX_PREFIXED,  # как отдаёт TronGrid REST: с префиксом 41
            USDT_HEX_BODY.upper(),  # hex в верхнем регистре
            "0x" + USDT_HEX_BODY,  # с 0x
            "0x" + USDT_HEX_PREFIXED,
            USDT.contract,  # base58
        ],
    )
    def test_all_known_forms_normalize_identically(self, form: str) -> None:
        """Провайдеры отдают один и тот же адрес по-разному — это нормально."""
        assert normalize_address(form) == USDT.contract

    def test_lowercased_base58_is_rejected(self) -> None:
        """base58 регистрозависим, и «починить» регистр нельзя.

        `tr7nhqje…` — это не тот же адрес в другом регистре, а другая строка
        с другой контрольной суммой. Принять её значило бы зачислить платёж
        неизвестно куда. Лучше явный отказ.
        """
        with pytest.raises(UnsupportedAddress):
            normalize_address(USDT.contract.lower())

    def test_unprefixed_hex_round_trips(self) -> None:
        assert normalize_address(USDT_HEX_BODY) == USDT.contract
        assert normalize_address(USDT_HEX_PREFIXED) == USDT.contract

    def test_wrong_prefix_rejected(self) -> None:
        """Префикс 41 — это признак адреса Tron, а не произвольный байт."""
        with pytest.raises(UnsupportedAddress):
            normalize_address("42" + USDT_HEX_BODY)

    def test_truncated_hex_rejected(self) -> None:
        with pytest.raises(UnsupportedAddress):
            normalize_address(USDT_HEX_BODY[:-2])


class TestFailureModes:
    def test_failed_receipt_is_skipped(self, captured: dict) -> None:
        """Упавшая транзакция не должна выдавать товар."""
        broken = json.loads(json.dumps(captured["transactions"]))
        for info in broken:
            info["receipt"]["result"] = "REVERT"
        assert parse_block_transaction_infos(broken, block_number=1) == []

    def test_unparseable_address_warns(self, caplog) -> None:
        """Молчаливая потеря переводов — худший отказ, о нём надо узнать из логов."""
        reset_address_format_warning()
        log = {
            "address": "не-адрес",
            "topics": [
                "ddf252ad1be2c89b69c2b068fc378daa952ba7f163c4a11628f55a4df523b3ef",
                "000000000000000000000000" + "ab" * 20,
                "000000000000000000000000" + "cd" * 20,
            ],
            "data": "0000000000000000000000000000000000000000000000000000000000000064",
        }
        with caplog.at_level(logging.WARNING):
            assert decode_trc20_transfer(log, block_number=1, tx_hash="a" * 64, log_index=0) is None
        assert any("не разобран" in record.message for record in caplog.records)

    def test_warning_is_emitted_once(self, caplog) -> None:
        """Иначе смена формата утонула бы в спаме на каждом блоке."""
        reset_address_format_warning()
        with caplog.at_level(logging.WARNING):
            for _ in range(10):
                _warn_address_format("мусор")
        assert sum("не разобран" in record.message for record in caplog.records) == 1

    def test_non_transfer_logs_are_ignored(self) -> None:
        """В блоке большинство логов — посторонние, падать на них нельзя."""
        assert (
            decode_trc20_transfer(
                {"address": USDT_HEX_BODY, "topics": ["00" * 32], "data": "00" * 32},
                block_number=1,
                tx_hash="a" * 64,
                log_index=0,
            )
            is None
        )

    def test_zero_amount_is_ignored(self) -> None:
        log = {
            "address": USDT_HEX_BODY,
            "topics": [
                "ddf252ad1be2c89b69c2b068fc378daa952ba7f163c4a11628f55a4df523b3ef",
                "000000000000000000000000" + "ab" * 20,
                "000000000000000000000000" + "cd" * 20,
            ],
            "data": "00" * 32,
        }
        assert decode_trc20_transfer(log, block_number=1, tx_hash="a" * 64, log_index=0) is None

    def test_empty_block_list(self) -> None:
        assert parse_block_transaction_infos([], block_number=1) == []

    def test_missing_logs_key(self) -> None:
        infos = [{"id": "a" * 64, "receipt": {"result": "SUCCESS"}}]
        assert parse_block_transaction_infos(infos, block_number=1) == []
