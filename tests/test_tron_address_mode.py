"""Чтение Tron по адресам: режим, который пришёл на смену перебору блоков.

Причина замены измерена на живой сети. При переборе блоков запросов столько
же, сколько блоков, а Tron делает блок каждые 3 секунды. Из России один
запрос идёт секунды, то есть чтение оказалось **медленнее цепи**: платёж
пролежал ненайденным 9 минут. Чтение по адресам делает один запрос
на мерчанта вместо запроса на блок.

Здесь проверяется не «стало быстрее», а сохранение смысла:

  * данные о переводе берутся из логов транзакции, а не из ответа индексатора.
    Индекс говорит лишь, какие транзакции посмотреть; сумму и получателя
    определяем сами. Если бы мы доверяли его числам, это был бы другой
    уровень доверия, чем для Tron сейчас;
  * номер блока и хеш блока тоже берутся у узла;
  * диапазон блоков соблюдается, хотя фильтр по времени нестрогий;
  * при недоступности v1 адаптер переходит на перебор блоков и больше
    не тратит запрос на попытку.
"""

from __future__ import annotations

import pytest

from invora.chains.base import ChainError, TransferEvent
from invora.chains.tron import (
    TRC20_TRANSFER_TOPIC,
    TronClient,
    TronV1Unsupported,
    b58check_decode,
    normalize_address,
)

TARGET = "TR7NHqjeKQxGTCi8q8ZY4pL8otSzgjLj6t"
SENDER = "TXFBqBbqJommqZf7BV8NNYzePh97UmJodJ"
USDT_HEX_BODY = "a614f803b6fd780986a42c78ec9c7f77e6ded13c"

BLOCK = 100
BLOCK_TS_MS = 1_700_000_000_000
NEXT_TS_MS = 1_700_000_030_000


def topic_for(address: str) -> str:
    payload = b58check_decode(normalize_address(address))
    return "00" * 12 + payload[1:].hex()


def transaction_info(*, amount: int, block: int = BLOCK, tx_id: str = "a" * 64) -> dict:
    """Ответ gettransactioninfobyid: то, что узел отдаёт про транзакцию."""
    return {
        "id": tx_id,
        "blockNumber": block,
        "receipt": {"result": "SUCCESS"},
        "log": [
            {
                "address": USDT_HEX_BODY,
                "topics": [
                    TRC20_TRANSFER_TOPIC,
                    topic_for(SENDER),
                    topic_for(TARGET),
                ],
                "data": f"{amount:064x}",
            }
        ],
    }


class FakeAddressClient(TronClient):
    """Клиент в режиме адресов: сеть подменена, но проверяется именно этот путь."""

    def __init__(self, *, rows: list[dict] | None = None, infos: dict | None = None) -> None:
        super().__init__(["https://rpc.example.tech"], scan_mode=TronClient.SCAN_ADDRESS)
        self.v1_calls: list[tuple[str, dict]] = []
        self.rpc_calls: list[str] = []
        self.rows = rows if rows is not None else [{"transaction_id": "a" * 64}]
        self.infos = infos if infos is not None else {"a" * 64: transaction_info(amount=500)}
        self.block_timestamps = {BLOCK: BLOCK_TS_MS, BLOCK + 1: NEXT_TS_MS}
        self.v1_fails = False
        self.v1_unsupported = False

    async def _get(self, path: str, params: dict) -> object:
        self.v1_calls.append((path, params))
        if self.v1_unsupported:
            raise TronV1Unsupported("узел без v1")
        if self.v1_fails:
            raise ChainError("временный сбой v1")
        return {"data": self.rows, "success": True}

    async def _call(self, path: str, payload: dict) -> object:
        self.rpc_calls.append(path)
        if path == "/wallet/getblockbynum":
            number = payload["num"]
            stamp = self.block_timestamps.get(number)
            if stamp is None:
                raise ChainError(f"нет блока {number}")
            return {
                "block_header": {"raw_data": {"timestamp": stamp}},
                "blockID": f"hash-{number}",
            }
        if path == "/wallet/gettransactioninfobyid":
            info = self.infos.get(payload["value"])
            if info is None:
                raise ChainError("транзакция не найдена")
            return info
        raise AssertionError(f"неожиданный запрос: {path}")

    async def transfers_in_block(self, block_number: int) -> list[TransferEvent]:  # pragma: no cover
        raise AssertionError("в режиме адресов перебор блоков не используется")


class TestAddressMode:
    async def test_transfer_is_returned(self) -> None:
        client = FakeAddressClient()
        result = await client.transfers_in_range(BLOCK, BLOCK + 1, {TARGET})
        assert result.complete is True
        assert result.last_block == BLOCK + 1
        assert len(result.events) == 1
        event = result.events[0]
        assert event.to_address == TARGET
        assert event.amount_raw == 500
        assert event.block_number == BLOCK
        assert event.block_hash == f"hash-{BLOCK}"

    async def test_one_request_per_address(self) -> None:
        """Смысл режима: запросов столько же, сколько адресов, а не блоков."""
        client = FakeAddressClient(rows=[])
        await client.transfers_in_range(BLOCK, BLOCK + 1, {TARGET})
        v1_paths = [path for path, _ in client.v1_calls]
        assert v1_paths == [f"/v1/accounts/{TARGET}/transactions/trc20"]

    async def test_time_window_is_derived_from_blocks(self) -> None:
        client = FakeAddressClient(rows=[])
        await client.transfers_in_range(BLOCK, BLOCK + 1, {TARGET})
        params = client.v1_calls[0][1]
        assert params["min_timestamp"] == BLOCK_TS_MS
        assert params["max_timestamp"] == NEXT_TS_MS
        assert params["only_to"] == "true"
        assert params["only_confirmed"] == "true"

    async def test_data_comes_from_logs_not_from_index(self) -> None:
        """Сумма и получатель — из лога транзакции, а не из ответа индексатора.

        Если бы мы брали числа из ответа v1, уровень доверия к Tron стал бы
        другим, чем сейчас: индекс решал бы, сколько денег пришло.
        """
        rows = [{"transaction_id": "a" * 64, "value": "999999", "to": TARGET}]
        client = FakeAddressClient(rows=rows, infos={"a" * 64: transaction_info(amount=500)})
        result = await client.transfers_in_range(BLOCK, BLOCK + 1, {TARGET})
        assert result.events[0].amount_raw == 500, "сумма взята из ответа индексатора"

    async def test_block_outside_range_is_skipped(self) -> None:
        """Фильтр по времени нестрогий, поэтому диапазон проверяется по номеру."""
        client = FakeAddressClient(
            rows=[{"transaction_id": "a" * 64}],
            infos={"a" * 64: transaction_info(amount=500, block=BLOCK + 50)},
        )
        result = await client.transfers_in_range(BLOCK, BLOCK + 1, {TARGET})
        assert result.events == []
        assert result.complete is True

    async def test_transfer_to_another_address_is_skipped(self) -> None:
        info = transaction_info(amount=500)
        info["log"][0]["topics"][2] = topic_for(SENDER)  # получатель — не наш
        client = FakeAddressClient(rows=[{"transaction_id": "a" * 64}], infos={"a" * 64: info})
        result = await client.transfers_in_range(BLOCK, BLOCK + 1, {TARGET})
        assert result.events == []

    async def test_duplicate_rows_are_deduplicated(self) -> None:
        client = FakeAddressClient(rows=[{"transaction_id": "a" * 64}, {"transaction_id": "a" * 64}])
        result = await client.transfers_in_range(BLOCK, BLOCK + 1, {TARGET})
        assert len(result.events) == 1

    async def test_transaction_info_is_cached(self) -> None:
        """Одна транзакция не должна запрашиваться дважды."""
        client = FakeAddressClient(
            rows=[{"transaction_id": "a" * 64}, {"transaction_id": "b" * 64}],
            infos={"a" * 64: transaction_info(amount=1), "b" * 64: transaction_info(amount=2)},
        )
        await client.transfers_in_range(BLOCK, BLOCK + 1, {TARGET})
        first = len([p for p in client.rpc_calls if p == "/wallet/gettransactioninfobyid"])
        await client.transfers_in_range(BLOCK, BLOCK + 1, {TARGET})
        second = len([p for p in client.rpc_calls if p == "/wallet/gettransactioninfobyid"])
        assert first == 2
        assert second == 2, "транзакции запрошены повторно"

    async def test_block_info_is_cached(self) -> None:
        client = FakeAddressClient()
        await client.transfers_in_range(BLOCK, BLOCK + 1, {TARGET})
        count = len([p for p in client.rpc_calls if p == "/wallet/getblockbynum"])
        await client.transfers_in_range(BLOCK, BLOCK + 1, {TARGET})
        assert len([p for p in client.rpc_calls if p == "/wallet/getblockbynum"]) == count

    async def test_unconfirmed_or_failed_transaction_is_skipped(self) -> None:
        info = transaction_info(amount=500)
        info["receipt"]["result"] = "REVERT"
        client = FakeAddressClient(rows=[{"transaction_id": "a" * 64}], infos={"a" * 64: info})
        result = await client.transfers_in_range(BLOCK, BLOCK + 1, {TARGET})
        assert result.events == []

    async def test_row_without_transaction_id_is_skipped(self) -> None:
        client = FakeAddressClient(rows=[{"value": "100"}])
        result = await client.transfers_in_range(BLOCK, BLOCK + 1, {TARGET})
        assert result.events == []


class TestFallbackToBlocks:
    async def test_unsupported_v1_switches_to_block_mode(self) -> None:
        client = FakeAddressClient()
        client.v1_unsupported = True
        read_blocks: list[int] = []

        async def fake_block(number: int) -> list[TransferEvent]:
            read_blocks.append(number)
            return []

        client.transfers_in_block = fake_block  # type: ignore[method-assign]
        result = await client.transfers_in_range(BLOCK, BLOCK + 1, {TARGET})

        assert client.scan_mode == TronClient.SCAN_BLOCK
        assert result.complete is True
        assert read_blocks == [BLOCK, BLOCK + 1]

    async def test_transient_failure_keeps_address_mode(self) -> None:
        """Один неудачный запрос не должен навсегда испортить режим работы.

        Иначе временный сбой сети переводил бы адаптер на медленное чтение
        до перезапуска — а именно от медленного чтения мы и уходили.
        """
        client = FakeAddressClient()
        client.v1_fails = True

        async def fake_block(number: int) -> list[TransferEvent]:
            return []

        client.transfers_in_block = fake_block  # type: ignore[method-assign]
        await client.transfers_in_range(BLOCK, BLOCK + 1, {TARGET})

        assert client.scan_mode == TronClient.SCAN_ADDRESS
        assert len(client.v1_calls) == 1

    async def test_transient_failure_falls_back_for_this_pass_only(self) -> None:
        client = FakeAddressClient()
        client.v1_fails = True
        read_blocks: list[int] = []

        async def fake_block(number: int) -> list[TransferEvent]:
            read_blocks.append(number)
            return []

        client.transfers_in_block = fake_block  # type: ignore[method-assign]
        result = await client.transfers_in_range(BLOCK, BLOCK + 1, {TARGET})

        assert result.complete is True, "проход должен быть выполнен запасным путём"
        assert read_blocks == [BLOCK, BLOCK + 1]

    async def test_switch_happens_only_once(self) -> None:
        """Второй проход не должен снова тратить запрос на попытку v1."""
        client = FakeAddressClient()
        client.v1_unsupported = True

        async def fake_block(number: int) -> list[TransferEvent]:
            return []

        client.transfers_in_block = fake_block  # type: ignore[method-assign]
        await client.transfers_in_range(BLOCK, BLOCK + 1, {TARGET})
        attempts_after_first = len(client.v1_calls)
        await client.transfers_in_range(BLOCK + 2, BLOCK + 3, {TARGET})

        assert len(client.v1_calls) == attempts_after_first, "v1 пробуется повторно"

    async def test_explicit_block_mode_never_calls_v1(self) -> None:
        client = FakeAddressClient()
        client._scan_mode = TronClient.SCAN_BLOCK  # noqa: SLF001

        async def fake_block(number: int) -> list[TransferEvent]:
            return []

        client.transfers_in_block = fake_block  # type: ignore[method-assign]
        await client.transfers_in_range(BLOCK, BLOCK + 1, {TARGET})
        assert client.v1_calls == []


class TestConfiguration:
    def test_unknown_mode_falls_back_to_address(self) -> None:
        client = TronClient(["https://rpc.example.tech"], scan_mode="чепуха")
        assert client.scan_mode == TronClient.SCAN_ADDRESS

    def test_block_mode_is_available(self) -> None:
        client = TronClient(["https://rpc.example.tech"], scan_mode=TronClient.SCAN_BLOCK)
        assert client.scan_mode == TronClient.SCAN_BLOCK

    def test_page_size_is_capped(self) -> None:
        client = TronClient(["https://rpc.example.tech"], v1_page_size=10_000)
        assert client._v1_page_size == 200  # noqa: SLF001
