"""Параллельное чтение блоков Tron: то, без чего платежи не находятся.

Tron делает блок каждые 3 секунды. Один запрос `gettransactioninfobyblocknum`
из медленной сети идёт около 4 секунд, поэтому **последовательное** чтение
медленнее, чем растёт цепь: курсор отстаёт всё сильнее и не догоняет никогда.

Это не теория. На живой сети перевод пролежал ненайденным 9 минут: матчер
отставал на 55 блоков, и разрыв рос. Поэтому здесь проверяется не «стало
быстрее», а сохранение смысла: порядок событий, отказ двигать курсор за
непрочитанный блок и собственно параллельность.
"""

from __future__ import annotations

import asyncio

import pytest

from invora.chains.base import ChainError, TransferEvent
from invora.chains.tron import (
    TRC20_TRANSFER_TOPIC,
    TronClient,
    b58check_decode,
    normalize_address,
)

TARGET = "TR7NHqjeKQxGTCi8q8ZY4pL8otSzgjLj6t"
OTHER = "TXFBqBbqJommqZf7BV8NNYzePh97UmJodJ"


def event(block: int, to_address: str = TARGET, amount: int = 1) -> TransferEvent:
    return TransferEvent(
        network="tron",
        contract=TARGET,
        from_address=OTHER,
        to_address=to_address,
        amount_raw=amount,
        tx_hash=f"{block:064x}",
        log_index=0,
        block_number=block,
    )


class FakeChainClient(TronClient):
    """Клиент с подменённым чтением блока: сеть в тестах не нужна.

    Режим чтения задан явно как `block`: этот файл проверяет именно перебор
    блоков, а не чтение по адресам. Иначе тесты уходили бы в сеть первым
    же вызовом и проходили бы по запасному пути, ничего не проверяя.
    """

    def __init__(self, *, concurrency: int = 4) -> None:
        super().__init__(
            ["https://rpc.example.tech"],
            concurrency=concurrency,
            scan_mode=TronClient.SCAN_BLOCK,
        )
        self.requested: list[int] = []
        self.in_flight = 0
        self.max_in_flight = 0
        self.fail_on: int | None = None
        self.delay: dict[int, int] = {}
        self.blocks: dict[int, list[TransferEvent]] = {}

    async def transfers_in_block(self, block_number: int) -> list[TransferEvent]:
        self.requested.append(block_number)
        self.in_flight += 1
        self.max_in_flight = max(self.max_in_flight, self.in_flight)
        try:
            # Уступаем управление, чтобы параллельные задачи успели начаться:
            # без этого проверка параллельности ничего бы не показывала.
            for _ in range(3):
                await asyncio.sleep(0)
            if self.fail_on == block_number:
                raise ChainError(f"блок {block_number} не прочитан")
            return self.blocks.get(block_number, [])
        finally:
            self.in_flight -= 1


class TestConcurrency:
    async def test_blocks_are_read_in_parallel(self) -> None:
        client = FakeChainClient(concurrency=4)
        result = await client.transfers_in_range(1, 4, {TARGET})
        assert result.complete is True
        assert client.max_in_flight == 4, "блоки читаются не параллельно"

    async def test_concurrency_respects_the_limit(self) -> None:
        client = FakeChainClient(concurrency=3)
        await client.transfers_in_range(1, 12, {TARGET})
        assert client.max_in_flight == 3
        assert len(client.requested) == 12

    async def test_single_block_still_works(self) -> None:
        client = FakeChainClient(concurrency=8)
        result = await client.transfers_in_range(500, 500, {TARGET})
        assert result.complete is True
        assert result.last_block == 500
        assert client.max_in_flight == 1


class TestRangeSemantics:
    async def test_events_are_ordered_by_block(self) -> None:
        """Порядок ответов не должен влиять на порядок событий."""
        client = FakeChainClient(concurrency=4)
        for block in range(1, 5):
            client.blocks[block] = [event(block, amount=block)]

        result = await client.transfers_in_range(1, 4, {TARGET})
        assert [e.block_number for e in result.events] == [1, 2, 3, 4]
        assert [e.amount_raw for e in result.events] == [1, 2, 3, 4]

    async def test_only_matching_recipients_are_returned(self) -> None:
        client = FakeChainClient(concurrency=4)
        client.blocks[2] = [event(2, to_address=TARGET), event(2, to_address=OTHER)]

        result = await client.transfers_in_range(1, 4, {TARGET})
        assert [e.to_address for e in result.events] == [TARGET]

    async def test_error_stops_cursor_before_the_failed_block(self) -> None:
        """Дыра в чтении: всё после неё не считается прочитанным."""
        client = FakeChainClient(concurrency=4)
        client.fail_on = 3

        result = await client.transfers_in_range(1, 4, {TARGET})
        assert result.complete is False
        assert result.last_block == 2, "курсор перескочил непрочитанный блок"
        assert "блок 3" in (result.error or "")

    async def test_error_in_first_block_keeps_cursor_put(self) -> None:
        client = FakeChainClient(concurrency=4)
        client.fail_on = 1

        result = await client.transfers_in_range(1, 4, {TARGET})
        assert result.complete is False
        assert result.last_block == 0

    async def test_events_before_the_error_are_kept(self) -> None:
        """Найденное до сбоя терять нельзя: его повторно уже не найти."""
        client = FakeChainClient(concurrency=4)
        client.blocks[1] = [event(1)]
        client.blocks[2] = [event(2)]
        client.fail_on = 3

        result = await client.transfers_in_range(1, 4, {TARGET})
        assert [e.block_number for e in result.events] == [1, 2]
        assert result.last_block == 2

    async def test_recovery_continues_from_the_documented_block(self) -> None:
        """Следующий проход обязан начаться ровно с непрочитанного блока."""
        client = FakeChainClient(concurrency=4)
        client.fail_on = 3
        first = await client.transfers_in_range(1, 4, {TARGET})

        client.fail_on = None
        client.requested.clear()
        second = await client.transfers_in_range(first.last_block + 1, 4, {TARGET})

        assert second.complete is True
        assert client.requested[0] == 3

    async def test_empty_addresses_make_no_requests(self) -> None:
        client = FakeChainClient()
        result = await client.transfers_in_range(1, 100, set())
        assert result.events == []
        assert result.last_block == 0
        assert client.requested == []

    async def test_reversed_range_makes_no_requests(self) -> None:
        client = FakeChainClient()
        result = await client.transfers_in_range(200, 100, {TARGET})
        assert result.last_block == 199
        assert client.requested == []


class TestBlockHash:
    """Хеш блока нужен конфирмеру, чтобы замечать реорги.

    В ответе `gettransactioninfobyblocknum` поля `blockHash` НЕТ — раньше
    адаптер брал именно его, поэтому хеш всегда оставался пустым и поиск
    реоргов в режиме блоков не работал вовсе. Нашлось сравнением режимов
    на живой цепи: два режима нашли один и тот же перевод, но с разными
    хешами блока.
    """

    @staticmethod
    def make_client(infos: list[dict], *, block_hash: str = "BLOCKHASH1"):
        calls: list[str] = []
        client = TronClient(["https://rpc.example.tech"], scan_mode=TronClient.SCAN_BLOCK)

        async def fake_call(path: str, payload: dict) -> object:
            calls.append(path)
            if path == "/wallet/gettransactioninfobyblocknum":
                return infos
            if path == "/wallet/getblockbynum":
                return {
                    "block_header": {"raw_data": {"timestamp": 1_700_000_000_000}},
                    "blockID": block_hash,
                }
            raise AssertionError(path)

        client._call = fake_call  # type: ignore[method-assign]
        return client, calls

    @staticmethod
    def transfer_info() -> dict:
        payload = b58check_decode(normalize_address(TARGET))
        return {
            "id": "b" * 64,
            "receipt": {"result": "SUCCESS"},
            "log": [
                {
                    "address": "a614f803b6fd780986a42c78ec9c7f77e6ded13c",
                    "topics": [
                        TRC20_TRANSFER_TOPIC,
                        "00" * 12 + b58check_decode(normalize_address(OTHER))[1:].hex(),
                        "00" * 12 + payload[1:].hex(),
                    ],
                    "data": f"{1000:064x}",
                }
            ],
        }

    async def test_hash_is_attached_when_transfers_exist(self) -> None:
        client, calls = self.make_client([self.transfer_info()])
        events = await client.transfers_in_block(500)
        assert len(events) == 1
        assert events[0].block_hash == "BLOCKHASH1"
        assert "/wallet/getblockbynum" in calls

    async def test_hash_is_not_requested_for_empty_block(self) -> None:
        client, calls = self.make_client([])
        assert await client.transfers_in_block(500) == []
        assert calls == ["/wallet/gettransactioninfobyblocknum"]

    async def test_hash_is_not_requested_when_no_transfer_logs(self) -> None:
        client, calls = self.make_client([{"id": "c" * 64, "receipt": {"result": "SUCCESS"}}])
        assert await client.transfers_in_block(500) == []
        assert calls == ["/wallet/gettransactioninfobyblocknum"]

    async def test_hash_is_cached_between_blocks(self) -> None:
        """Один блок не должен запрашиваться дважды."""
        client, calls = self.make_client([self.transfer_info()])
        await client.transfers_in_block(500)
        await client.transfers_in_block(500)
        assert calls.count("/wallet/getblockbynum") == 1


class TestConfiguration:
    def test_concurrency_must_be_positive(self) -> None:
        assert TronClient(["https://rpc.example.tech"], concurrency=0)._concurrency == 1  # noqa: SLF001

    def test_default_concurrency(self) -> None:
        client = TronClient(["https://rpc.example.tech"])
        assert client._concurrency == TronClient.DEFAULT_CONCURRENCY  # noqa: SLF001
