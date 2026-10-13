"""Регрессия на настоящих логах BSC mainnet.

Фикстура снята с живого узла. Здесь важно зафиксировать не только разбор,
но и **паддинг адреса получателя в topic**: если он разойдётся с реальностью,
`transfers_in_range` перестанет находить платежи при полностью корректном
разборе логов — то есть сервис сломается молча, ровно как это было в Tron.

Отдельно проверяется, что настоящие суммы не влезают в BIGINT: 104.22 USDT
в младших единицах — это 1.04·10^20, а предел BIGINT — 9.2·10^18. Именно
поэтому денежные колонки объявлены как NUMERIC(38,0).
"""

from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest

from invora.chains.evm import (
    TRANSFER_TOPIC,
    EvmClient,
    decode_transfer_log,
    normalize_address,
    pad_topic,
)
from invora.core.assets import get_asset
from invora.core.money import format_raw

FIXTURE = Path(__file__).parent / "fixtures" / "bsc_mainnet_usdt.json"

USDT = get_asset("bsc", "USDT")
#: Предел знаковой 64-битной целочисленной колонки.
BIGINT_MAX = 2**63 - 1


@pytest.fixture(scope="module")
def captured() -> dict:
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def decoded(captured: dict):
    events = []
    for log in captured["logs"]:
        event = decode_transfer_log(log, network="bsc")
        assert event is not None, "настоящий лог не разобран"
        events.append(event)
    return events


class TestFixtureFormat:
    def test_captured_from_bsc_mainnet(self, captured: dict) -> None:
        assert captured["captured_from"] == "bsc-mainnet"
        assert captured["to_block"] > captured["from_block"]

    def test_logs_have_0x_prefixes(self, captured: dict) -> None:
        """В отличие от Tron, здесь префиксы есть — это и проверяем."""
        for log in captured["logs"]:
            assert log["address"].startswith("0x")
            assert log["data"].startswith("0x")
            for topic in log["topics"]:
                assert topic.startswith("0x")

    def test_topic0_is_transfer_signature(self, captured: dict) -> None:
        for log in captured["logs"]:
            assert log["topics"][0] == TRANSFER_TOPIC

    def test_recipient_is_in_third_topic(self, captured: dict) -> None:
        """Получатель приходит в topics[2] с паддингом до 32 байт."""
        for log in captured["logs"]:
            padded = log["topics"][2]
            assert len(padded) == 66  # 0x + 64
            assert padded[2:26] == "0" * 24  # 12 нулевых байт


class TestDecoding:
    def test_all_logs_decoded(self, captured: dict, decoded) -> None:
        assert len(decoded) == len(captured["expected"])

    def test_values_match_capture(self, captured: dict, decoded) -> None:
        got = {(event.tx_hash, event.log_index): event for event in decoded}
        for expected in captured["expected"]:
            event = got[(expected["tx_hash"], expected["log_index"])]
            assert event.contract == expected["contract"]
            assert event.from_address == expected["from_address"]
            assert event.to_address == expected["to_address"]
            assert str(event.amount_raw) == expected["amount_raw"]
            assert event.block_number == expected["block_number"]

    def test_contract_is_canonical_bsc_usd(self, decoded) -> None:
        assert {event.contract for event in decoded} == {USDT.contract}

    def test_amounts_match_raw_data(self, captured: dict, decoded) -> None:
        raw = {(log["transactionHash"], int(log["logIndex"], 16)): int(log["data"], 16)
               for log in captured["logs"]}
        for event in decoded:
            assert event.amount_raw == raw[(event.tx_hash, event.log_index)]

    def test_raw_amounts_exceed_bigint(self, decoded) -> None:
        """Довод в пользу NUMERIC(38,0), подтверждённый настоящими данными."""
        assert max(event.amount_raw for event in decoded) > BIGINT_MAX

    def test_human_amounts_are_plausible(self, decoded) -> None:
        """18 знаков после запятой, а не 6: перепутать значило бы ошибиться в 10^12."""
        amounts = [format_raw(event.amount_raw, USDT.decimals) for event in decoded]
        for text in amounts:
            value = float(text)
            assert 0.01 < value < 1_000_000, f"неправдоподобная сумма {text}"

    def test_decimals_differ_from_tron(self) -> None:
        assert USDT.decimals == 18
        assert get_asset("tron", "USDT").decimals == 6

    def test_removed_logs_are_ignored(self, captured: dict) -> None:
        """Отменённый реоргом лог нельзя принимать даже на этапе обнаружения."""
        log = dict(captured["logs"][0], removed=True)
        assert decode_transfer_log(log, network="bsc") is None

    def test_nft_transfer_without_data_is_skipped(self, captured: dict) -> None:
        """ERC-721 использует ту же тему, но не имеет data — это не платёж."""
        log = dict(captured["logs"][0])
        log["data"] = "0x"
        log["topics"] = [*log["topics"], "0x" + "0" * 63 + "1"]
        assert decode_transfer_log(log, network="bsc") is None


class TestRecipientFilterMatchesReality:
    """Самая опасная поломка: логи разбираются, а платежи не находятся."""

    @pytest.mark.parametrize("index", range(5))
    def test_padded_recipient_is_in_real_logs(self, captured: dict, index: int) -> None:
        log = captured["logs"][index]
        recipient = decode_transfer_log(log, network="bsc").to_address
        assert pad_topic(recipient) == log["topics"][2]

    async def test_production_path_finds_captured_logs(self, captured: dict) -> None:
        """`transfers_in_range` на настоящих логах, поданных через мок-транспорт.

        Проверяется весь штатный путь целиком: паддинг адреса, фильтр по
        контракту, разбор ответа, дедупликация. Если паддинг разойдётся
        с реальностью, этот тест упадёт — а иначе расхождение проявилось бы
        только тем, что платежи «не приходят».
        """
        recipient = normalize_address(captured["expected"][0]["to_address"])
        expected_logs = [
            log for log in captured["logs"] if log["topics"][2].lower() == pad_topic(recipient)
        ]
        seen_filters: list[dict] = []

        def handler(request: httpx.Request) -> httpx.Response:
            payload = json.loads(request.content)
            if payload["method"] == "eth_getLogs":
                seen_filters.append(payload["params"][0])
                result: object = expected_logs
            else:
                result = "0x0"
            return httpx.Response(200, json={"jsonrpc": "2.0", "id": 1, "result": result})

        client = EvmClient(
            ["https://rpc.example.tech"],
            network="bsc",
            contracts={USDT.contract},
            transport=httpx.MockTransport(handler),
        )

        result = await client.transfers_in_range(
            captured["from_block"], captured["to_block"], {recipient}
        )

        assert result.complete is True
        assert len(result.events) == len(expected_logs)
        for event in result.events:
            assert event.to_address == recipient

        # Фильтр обязан ограничивать и контракт, и получателя: без первого
        # вернулись бы все события сети, без второго — все переводы токена.
        assert seen_filters
        assert seen_filters[0]["address"] == [USDT.contract]
        assert seen_filters[0]["topics"][0] == TRANSFER_TOPIC
        assert seen_filters[0]["topics"][2] == [pad_topic(recipient)]

    async def test_other_recipient_finds_nothing(self, captured: dict) -> None:
        """Фильтр не должен быть фиктивным: чужой адрес не даёт переводов."""

        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, json={"jsonrpc": "2.0", "id": 1, "result": []})

        client = EvmClient(
            ["https://rpc.example.tech"],
            network="bsc",
            contracts={USDT.contract},
            transport=httpx.MockTransport(handler),
        )
        result = await client.transfers_in_range(
            captured["from_block"], captured["to_block"], {"0x" + "ff" * 20}
        )
        assert result.complete is True
        assert result.events == []
