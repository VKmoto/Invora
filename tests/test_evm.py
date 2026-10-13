"""Тесты EVM-адаптера (BSC).

Здесь дороже всего ошибиться в двух местах: приведение адреса к канону и
разбор логов. Первое приводит к «потерянным» платежам, второе — к приёму
чужих событий за свои.
"""

from __future__ import annotations

import json

import httpx
import pytest

from invora.chains.base import UnsupportedAddress
from invora.chains.evm import (
    TRANSFER_TOPIC,
    EvmClient,
    address_from_topic,
    decode_transfer_log,
    normalize_address,
    pad_topic,
)

BSC_USDT = "0x55d398326f99059fF775485246999027B3197955"
PAYER = "0x1111111111111111111111111111111111111111"
RECIPIENT = "0x2222222222222222222222222222222222222222"
RPC_URL = "https://bsc-rpc.test"


def topic_of(address: str) -> str:
    return pad_topic(address)


def amount_data(amount_raw: int) -> str:
    return "0x" + f"{amount_raw:064x}"


def make_log(
    *,
    to_address: str = RECIPIENT,
    amount_raw: int = 10 * 10**18,
    contract: str = BSC_USDT,
    block_number: int = 100,
    log_index: int = 0,
    tx_hash: str = "0x" + "ab" * 32,
    topic0: str = TRANSFER_TOPIC,
    data: str | None = None,
    removed: bool = False,
) -> dict:
    return {
        "address": contract,
        "topics": [topic0, topic_of(PAYER), topic_of(to_address)],
        "data": amount_data(amount_raw) if data is None else data,
        "blockNumber": hex(block_number),
        "blockHash": "0x" + "cd" * 32,
        "transactionHash": tx_hash,
        "logIndex": hex(log_index),
        "removed": removed,
    }


def make_transport(handler):
    """Обработчик JSON-RPC: возвращает результат по имени метода.

    Порядок проверок важен: `RpcError` — тоже `Exception`, но означает
    корректный ответ с полем `error`, а не сбой транспорта.
    """

    def transport_handler(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content)
        method = payload["method"]
        outcome = handler(method, payload.get("params") or [])
        if isinstance(outcome, RpcError):
            return httpx.Response(
                200, json={"jsonrpc": "2.0", "id": 1, "error": outcome.body}
            )
        if isinstance(outcome, Exception):
            raise outcome
        return httpx.Response(200, json={"jsonrpc": "2.0", "id": 1, "result": outcome})

    return httpx.MockTransport(transport_handler)


class RpcError(Exception):
    def __init__(self, body: dict) -> None:
        super().__init__(str(body))
        self.body = body


def make_client(handler, **kwargs) -> EvmClient:
    return EvmClient(
        [RPC_URL],
        network="bsc",
        contracts={BSC_USDT},
        transport=make_transport(handler),
        **kwargs,
    )


class TestNormalizeAddress:
    def test_lowercases_and_adds_prefix(self) -> None:
        assert normalize_address(BSC_USDT) == BSC_USDT.lower()

    def test_accepts_without_prefix(self) -> None:
        assert normalize_address(BSC_USDT[2:]) == BSC_USDT.lower()

    def test_accepts_upper_case(self) -> None:
        assert normalize_address(BSC_USDT.upper()) == BSC_USDT.lower()

    def test_whitespace_tolerated(self) -> None:
        assert normalize_address(f"  {BSC_USDT}  ") == BSC_USDT.lower()

    @pytest.mark.parametrize(
        "bad",
        [
            "",
            "0x",
            "не адрес",
            "0x1234",  # короткий
            "0x" + "1" * 41,  # длинный
            "0x" + "z" * 40,  # не hex
        ],
    )
    def test_rejects_garbage(self, bad: str) -> None:
        with pytest.raises(UnsupportedAddress):
            normalize_address(bad)

    def test_rejects_non_string(self) -> None:
        with pytest.raises(UnsupportedAddress):
            normalize_address(None)  # type: ignore[arg-type]

    def test_does_not_enforce_eip55(self) -> None:
        """Неверная контрольная сумма не должна блокировать корректный адрес."""
        assert normalize_address("0x" + "aB" * 20) == "0x" + "ab" * 20


class TestTopics:
    def test_pad_topic_shape(self) -> None:
        padded = pad_topic(RECIPIENT)
        assert len(padded) == 66  # 0x + 64
        assert padded[2:26] == "0" * 24
        assert padded[26:] == RECIPIENT[2:]

    def test_roundtrip(self) -> None:
        assert address_from_topic(pad_topic(RECIPIENT)) == RECIPIENT.lower()

    def test_wrong_length_rejected(self) -> None:
        with pytest.raises(UnsupportedAddress, match="32 байта"):
            address_from_topic("0x" + "ab" * 10)

    def test_non_hex_rejected(self) -> None:
        with pytest.raises(UnsupportedAddress):
            address_from_topic("0x" + "z" * 64)


class TestDecodeTransferLog:
    def test_valid_log(self) -> None:
        event = decode_transfer_log(make_log(amount_raw=1_500_000_000_000_000_000), network="bsc")
        assert event is not None
        assert event.network == "bsc"
        assert event.to_address == RECIPIENT.lower()
        assert event.from_address == PAYER.lower()
        assert event.contract == BSC_USDT.lower()
        assert event.amount_raw == 1_500_000_000_000_000_000
        assert event.block_number == 100
        assert event.log_index == 0
        assert event.block_hash == "0x" + "cd" * 32

    def test_eighteen_decimals_are_preserved(self) -> None:
        """У BSC-USD 18 знаков: 1 токен — это 10^18, а не 10^6."""
        event = decode_transfer_log(make_log(amount_raw=10**18), network="bsc")
        assert event is not None
        assert event.amount_raw == 10**18

    def test_tx_hash_is_lowercased(self) -> None:
        log = make_log(tx_hash="0x" + "AB" * 32)
        event = decode_transfer_log(log, network="bsc")
        assert event is not None
        assert event.tx_hash == "0x" + "ab" * 32

    def test_removed_log_is_skipped(self) -> None:
        """Отменённый реоргом лог нельзя принимать даже при обнаружении."""
        assert decode_transfer_log(make_log(removed=True), network="bsc") is None

    def test_foreign_topic_skipped(self) -> None:
        log = make_log(topic0="0x" + "ff" * 32)
        assert decode_transfer_log(log, network="bsc") is None

    def test_too_few_topics_skipped(self) -> None:
        log = make_log()
        log["topics"] = [TRANSFER_TOPIC, topic_of(PAYER)]
        assert decode_transfer_log(log, network="bsc") is None

    def test_zero_amount_skipped(self) -> None:
        assert decode_transfer_log(make_log(amount_raw=0), network="bsc") is None

    def test_empty_data_skipped(self) -> None:
        assert decode_transfer_log(make_log(data="0x"), network="bsc") is None

    def test_malformed_data_skipped(self) -> None:
        assert decode_transfer_log(make_log(data="0xzz"), network="bsc") is None

    def test_bad_contract_skipped(self) -> None:
        assert decode_transfer_log(make_log(contract="плохой"), network="bsc") is None

    def test_missing_tx_hash_skipped(self) -> None:
        log = make_log()
        log["transactionHash"] = ""
        assert decode_transfer_log(log, network="bsc") is None

    def test_dedup_key_uses_log_index(self) -> None:
        first = decode_transfer_log(make_log(log_index=0), network="bsc")
        second = decode_transfer_log(make_log(log_index=1), network="bsc")
        assert first is not None and second is not None
        assert first.dedup_key != second.dedup_key


class TestClientConstruction:
    def test_rejects_empty_contracts(self) -> None:
        """Без фильтра по контракту eth_getLogs вернул бы всю сеть."""
        with pytest.raises(Exception, match="контракт"):
            EvmClient([RPC_URL], network="bsc", contracts=set())

    def test_rejects_empty_rpc_list(self) -> None:
        with pytest.raises(Exception, match="RPC"):
            EvmClient([], network="bsc", contracts={BSC_USDT})


class TestClientCalls:
    async def test_latest_block(self) -> None:
        client = make_client(lambda method, params: "0x1234")
        assert await client.latest_block() == 0x1234

    async def test_block_hash_lowercased(self) -> None:
        client = make_client(lambda method, params: {"hash": "0x" + "AB" * 32})
        assert await client.block_hash(5) == "0x" + "ab" * 32

    async def test_block_hash_missing(self) -> None:
        client = make_client(lambda method, params: None)
        assert await client.block_hash(5) is None

    async def test_rpc_error_is_raised(self) -> None:
        from invora.chains.base import ChainError

        client = make_client(
            lambda method, params: RpcError({"code": -32000, "message": "limit exceeded"})
        )
        with pytest.raises(ChainError, match="limit exceeded"):
            await client.latest_block()

    async def test_transport_failure_is_raised(self) -> None:
        from invora.chains.base import ChainError

        def handler(method: str, params: list):
            return httpx.ConnectError("сеть недоступна")

        client = make_client(handler)
        with pytest.raises(ChainError, match="недоступны"):
            await client.latest_block()


class TestTransfersInRange:
    async def test_request_shape(self) -> None:
        captured: list[tuple[str, list]] = []

        def handler(method: str, params: list):
            captured.append((method, params))
            return [make_log()]

        client = make_client(handler)
        result = await client.transfers_in_range(100, 200, {RECIPIENT})

        method, params = captured[0]
        assert method == "eth_getLogs"
        query = params[0]
        assert query["fromBlock"] == hex(100)
        assert query["toBlock"] == hex(200)
        assert query["address"] == [BSC_USDT.lower()]
        # Получатель ищется на стороне провайдера — это и есть оптимизация.
        assert query["topics"][0] == TRANSFER_TOPIC
        assert query["topics"][1] is None
        assert query["topics"][2] == [pad_topic(RECIPIENT)]
        assert result.complete is True
        assert result.last_block == 200
        assert len(result.events) == 1

    async def test_no_addresses_makes_no_request(self) -> None:
        calls: list[str] = []

        def handler(method: str, params: list):
            calls.append(method)
            return []

        client = make_client(handler)
        result = await client.transfers_in_range(100, 200, set())

        assert calls == []
        # Курсор не двигается: искать было нечего, но и читать нечего.
        assert result.last_block == 99
        assert result.complete is True

    async def test_empty_range(self) -> None:
        client = make_client(lambda method, params: [])
        result = await client.transfers_in_range(200, 100, {RECIPIENT})
        assert result.last_block == 199

    async def test_chunks_wide_range(self) -> None:
        ranges: list[tuple[str, str]] = []

        def handler(method: str, params: list):
            query = params[0]
            ranges.append((query["fromBlock"], query["toBlock"]))
            return []

        client = make_client(handler, max_blocks_per_request=2000)
        result = await client.transfers_in_range(0, 4999, {RECIPIENT})

        assert ranges == [(hex(0), hex(1999)), (hex(2000), hex(3999)), (hex(4000), hex(4999))]
        assert result.last_block == 4999
        assert result.complete is True

    async def test_chunks_address_batches(self) -> None:
        batches: list[int] = []

        def handler(method: str, params: list):
            batches.append(len(params[0]["topics"][2]))
            return []

        addresses = {"0x" + f"{index:040x}" for index in range(250)}
        client = make_client(handler, max_addresses_per_request=100)
        result = await client.transfers_in_range(10, 20, addresses)

        assert batches == [100, 100, 50]
        assert result.complete is True

    async def test_incomplete_range_reports_last_read_block(self) -> None:
        """Заявленный прогресс не должен опережать реально прочитанное."""
        calls = {"count": 0}

        def handler(method: str, params: list):
            calls["count"] += 1
            if calls["count"] == 3:
                return RpcError({"code": -32000, "message": "too many results"})
            # Разные логи, иначе они схлопнулись бы по dedup_key.
            return [make_log(block_number=100, log_index=calls["count"])]

        client = make_client(handler, max_blocks_per_request=1000)
        result = await client.transfers_in_range(0, 5000, {RECIPIENT})

        assert result.complete is False
        assert result.error is not None
        # Успели прочитать два диапазона: 0..999 и 1000..1999.
        assert result.last_block == 1999
        assert len(result.events) == 2

    async def test_duplicate_logs_across_batches_are_deduped(self) -> None:
        """Один и тот же лог не должен прийти дважды из разных пачек адресов."""

        def handler(method: str, params: list):
            return [make_log()]

        addresses = {"0x" + f"{index:040x}" for index in range(5)}
        client = make_client(handler, max_addresses_per_request=2)
        result = await client.transfers_in_range(10, 20, addresses)

        assert len(result.events) == 1

    async def test_failed_batch_does_not_advance_last_block(self) -> None:
        """Пачка адресов не прошла — диапазон не считается прочитанным."""

        def handler(method: str, params: list):
            return RpcError({"code": -32000, "message": "boom"})

        client = make_client(handler)
        result = await client.transfers_in_range(50, 60, {RECIPIENT})

        assert result.complete is False
        assert result.last_block == 49
