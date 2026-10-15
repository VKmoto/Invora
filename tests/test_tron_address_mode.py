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

from invora.chains.base import NATIVE_CONTRACT, ChainError, TransferEvent
from invora.chains.tron import (
    TRC20_TRANSFER_TOPIC,
    TronClient,
    TronV1Unsupported,
    b58check_decode,
    normalize_address,
    parse_block_transaction_infos,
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

    def __init__(
        self,
        *,
        rows: list[dict] | None = None,
        infos: dict | None = None,
        overlap: int = 5,
    ) -> None:
        super().__init__(
            ["https://rpc.example.tech"],
            scan_mode=TronClient.SCAN_ADDRESS,
            address_overlap_blocks=overlap,
        )
        self.v1_calls: list[tuple[str, dict]] = []
        self.rpc_calls: list[str] = []
        self.rows = rows if rows is not None else [{"transaction_id": "a" * 64}]
        self.infos = infos if infos is not None else {"a" * 64: transaction_info(amount=500)}
        self.v1_fails = False
        self.v1_unsupported = False

    @staticmethod
    def timestamp_of(block: int) -> int:
        """Отметка времени любого блока: блоки Tron идут строго по 3 секунды."""
        return BLOCK_TS_MS + (block - BLOCK) * 3_000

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
            return {
                "block_header": {"raw_data": {"timestamp": self.timestamp_of(number)}},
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


class PagedAddressClient(TronClient):
    """Клиент, который отдаёт ответ постранично, как настоящий v1.

    Проверено на живом узле: продолжение приходит в `meta.fingerprint`,
    страницы не пересекаются, и запрос с этим значением отдаёт следующую
    часть. Раньше продолжение не запрашивалось, и всё, что не поместилось
    в первую страницу, исчезало молча.
    """

    def __init__(self, pages: list[list[dict]], *, max_v1_pages: int = 10) -> None:
        super().__init__(
            ["https://rpc.example.tech"],
            scan_mode=TronClient.SCAN_ADDRESS,
            max_v1_pages=max_v1_pages,
        )
        self.pages = pages
        self.v1_calls: list[tuple[str, dict]] = []

    async def _get(self, path: str, params: dict) -> object:
        self.v1_calls.append((path, dict(params)))
        index = int(params.get("fingerprint", "fp0").removeprefix("fp"))
        rows = self.pages[index] if index < len(self.pages) else []
        # Продолжение есть, пока остались непрочитанные страницы.
        meta = {"fingerprint": f"fp{index + 1}"} if index + 1 < len(self.pages) else {}
        return {"data": rows, "success": True, "meta": meta}


class TestPagination:
    """Продолжение ответа v1 обязано запрашиваться: иначе переводы теряются."""

    async def test_all_pages_are_read(self) -> None:
        pages = [
            [{"transaction_id": "a" * 64, "block_timestamp": 1, "token_info": {}}],
            [{"transaction_id": "b" * 64, "block_timestamp": 2, "token_info": {}}],
        ]
        client = PagedAddressClient(pages)

        rows = await client._v1_pages("/v1/accounts/X/transactions/trc20", {"limit": 1})

        assert len(rows) == 2, "прочитана только первая страница"
        assert len(client.v1_calls) == 2
        assert "fingerprint" not in client.v1_calls[0][1]
        assert client.v1_calls[1][1]["fingerprint"] == "fp1"

    async def test_pagination_stops_at_the_cap_and_says_so(self, caplog) -> None:
        """Потолок обязателен, но о его достижении надо сообщить.

        Сбойный узел может присылать `fingerprint` всегда — без потолка
        чтение превратилось бы в бесконечный цикл. Тихий потолок был бы
        такой же потерей платежей, только незаметной.
        """
        pages = [
            [{"transaction_id": "a" * 64, "block_timestamp": 1, "token_info": {}}],
            [{"transaction_id": "b" * 64, "block_timestamp": 2, "token_info": {}}],
            [{"transaction_id": "c" * 64, "block_timestamp": 3, "token_info": {}}],
        ]
        client = PagedAddressClient(pages, max_v1_pages=2)

        with caplog.at_level("WARNING"):
            rows = await client._v1_pages("/v1/accounts/X/transactions/trc20", {"limit": 1})

        assert len(rows) == 2
        assert len(client.v1_calls) == 2
        assert "продолжение ещё есть" in caplog.text

    async def test_single_page_needs_no_second_call(self) -> None:
        client = PagedAddressClient([[{"transaction_id": "a" * 64}]])

        rows = await client._v1_pages("/v1/accounts/X/transactions/trc20", {"limit": 1})

        assert len(rows) == 1
        assert len(client.v1_calls) == 1

    async def test_empty_page_stops_the_reading(self) -> None:
        """Пустая страница — признак конца, даже если продолжение указано."""
        client = PagedAddressClient([[], [{"transaction_id": "b" * 64}]])

        rows = await client._v1_pages("/v1/accounts/X/transactions/trc20", {"limit": 1})

        assert rows == []
        assert len(client.v1_calls) == 1

    async def test_broken_answer_does_not_loop(self) -> None:
        """Ответ не той формы не должен приводить к бесконечному чтению."""
        client = PagedAddressClient([[{"transaction_id": "a" * 64}]])

        async def broken(path: str, params: dict) -> object:  # noqa: ANN202
            return ["не объект"]

        client._get = broken  # type: ignore[method-assign]
        rows = await client._v1_pages("/v1/accounts/X/transactions/trc20", {"limit": 1})
        assert rows == []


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
        # Нижняя граница окна — позади курсора: см. тесты про задержку индекса.
        assert params["min_timestamp"] == FakeAddressClient.timestamp_of(BLOCK - 5)
        assert params["max_timestamp"] == FakeAddressClient.timestamp_of(BLOCK + 1)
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


class TestIndexerLag:
    """Индекс переводов наполняется с задержкой — и это надо пережить.

    Узел отдаёт блок сразу, а список переводов по адресу обновляется позже.
    Если сдвинуть курсор на прочитанный блок, а перевод появится в индексе
    после этого, мы его больше не спросим: платёж потеряется навсегда.
    Поэтому окно запроса начинается позади курсора, а повторы безопасны.
    """

    async def test_transfer_behind_cursor_is_still_found(self) -> None:
        client = FakeAddressClient(
            rows=[{"transaction_id": "a" * 64}],
            infos={"a" * 64: transaction_info(amount=777, block=BLOCK - 3)},
            overlap=5,
        )
        result = await client.transfers_in_range(BLOCK, BLOCK + 1, {TARGET})
        assert [e.amount_raw for e in result.events] == [777], (
            "перевод, появившийся в индексе с опозданием, потерян"
        )

    async def test_transfer_older_than_overlap_is_ignored(self) -> None:
        """Окно не бесконечное: иначе каждый проход тянул бы всю историю."""
        client = FakeAddressClient(
            rows=[{"transaction_id": "a" * 64}],
            infos={"a" * 64: transaction_info(amount=777, block=BLOCK - 50)},
            overlap=5,
        )
        result = await client.transfers_in_range(BLOCK, BLOCK + 1, {TARGET})
        assert result.events == []

    async def test_window_never_goes_below_zero(self) -> None:
        client = FakeAddressClient(rows=[], overlap=1000)
        await client.transfers_in_range(1, 2, {TARGET})
        assert client.v1_calls[0][1]["min_timestamp"] == FakeAddressClient.timestamp_of(0)


class TestModeEquivalence:
    """Переключение режима не должно менять то, как опознаётся платёж.

    Ключ идемпотентности — пара (хеш транзакции, индекс лога). Если бы режимы
    давали разные ключи, то платёж, найденный в одном режиме, был бы записан
    повторно при переходе на другой: инвойс получил бы двойную сумму.
    """

    async def test_dedup_key_is_the_same_in_both_modes(self) -> None:
        info = transaction_info(amount=1234)
        address_client = FakeAddressClient(rows=[{"transaction_id": "a" * 64}], infos={"a" * 64: info})
        address_result = await address_client.transfers_in_range(BLOCK, BLOCK, {TARGET})

        block_client = TronClient(["https://rpc.example.tech"], scan_mode=TronClient.SCAN_BLOCK)
        block_events = parse_block_transaction_infos([info], block_number=BLOCK)

        assert address_result.events, "режим адресов не нашёл перевод"
        assert block_events, "разбор блока не нашёл перевод"
        assert address_result.events[0].dedup_key == block_events[0].dedup_key
        assert address_result.events[0].amount_raw == block_events[0].amount_raw
        assert address_result.events[0].to_address == block_events[0].to_address

    async def test_second_pass_over_the_same_window_is_bounded(self) -> None:
        """Повторный проход возвращает то же — и это штатно, а не ошибка.

        Матчер распознаёт повтор как дубликат по ключу, поэтому перекрытие
        окна не приводит к двойному зачислению.
        """
        client = FakeAddressClient(rows=[{"transaction_id": "a" * 64}])
        first = await client.transfers_in_range(BLOCK, BLOCK + 1, {TARGET})
        second = await client.transfers_in_range(BLOCK, BLOCK + 1, {TARGET})
        assert [e.dedup_key for e in first.events] == [e.dedup_key for e in second.events]


def hex41(address: str) -> str:
    """Адрес Tron в hex-форме с префиксом 41: так его отдаёт узел."""
    return "41" + b58check_decode(normalize_address(address))[1:].hex()


class TestNativeTransfers:
    """Нативные переводы TRX: монеты сети вместо токена.

    Зачислять их нельзя — в реестре активов такого контракта нет. Но замечать
    нужно: на живом платеже плательщик отправил TRX вместо USDT на точную сумму
    инвойса, и сервис не сказал об этом ничего.
    """

    @staticmethod
    def row(
        *,
        amount: int = 1_006_897,
        block: int = BLOCK,
        contract_type: str = "TransferContract",
        ret: str = "SUCCESS",
        to_address: str | None = None,
        tx: str = "a" * 64,
    ) -> dict:
        return {
            "txID": tx,
            "blockNumber": block,
            "ret": [{"contractRet": ret}],
            "raw_data": {
                "contract": [
                    {
                        "type": contract_type,
                        "parameter": {
                            "value": {
                                "amount": amount,
                                "owner_address": hex41(SENDER),
                                "to_address": hex41(to_address or TARGET),
                            }
                        },
                    }
                ]
            },
        }

    async def test_transfer_is_decoded(self) -> None:
        client = FakeAddressClient(rows=[self.row()])
        events = await client.native_transfers_in_range(BLOCK, BLOCK + 1, {TARGET})

        assert len(events) == 1
        event = events[0]
        assert event.amount_raw == 1_006_897
        assert event.contract == NATIVE_CONTRACT
        assert event.to_address == TARGET, "адрес не приведён к base58"
        assert event.from_address == SENDER
        assert event.block_number == BLOCK
        assert event.log_index == 0

    async def test_one_request_per_address(self) -> None:
        client = FakeAddressClient(rows=[])
        await client.native_transfers_in_range(BLOCK, BLOCK + 1, {TARGET})
        assert [path for path, _ in client.v1_calls] == [
            f"/v1/accounts/{TARGET}/transactions"
        ]

    async def test_smart_contract_call_is_skipped(self) -> None:
        """Вызов контракта — это перевод токена, а не монеты сети."""
        client = FakeAddressClient(rows=[self.row(contract_type="TriggerSmartContract")])
        assert await client.native_transfers_in_range(BLOCK, BLOCK + 1, {TARGET}) == []

    async def test_failed_transaction_is_skipped(self) -> None:
        """Упавшая транзакция денег не двигала."""
        client = FakeAddressClient(rows=[self.row(ret="REVERT")])
        assert await client.native_transfers_in_range(BLOCK, BLOCK + 1, {TARGET}) == []

    async def test_transfer_outside_range_is_skipped(self) -> None:
        client = FakeAddressClient(rows=[self.row(block=BLOCK + 500)])
        assert await client.native_transfers_in_range(BLOCK, BLOCK + 1, {TARGET}) == []

    async def test_zero_amount_is_skipped(self) -> None:
        client = FakeAddressClient(rows=[self.row(amount=0)])
        assert await client.native_transfers_in_range(BLOCK, BLOCK + 1, {TARGET}) == []

    async def test_foreign_recipient_is_skipped(self) -> None:
        client = FakeAddressClient(rows=[self.row(to_address=SENDER)])
        assert await client.native_transfers_in_range(BLOCK, BLOCK + 1, {TARGET}) == []

    async def test_empty_addresses_make_no_requests(self) -> None:
        client = FakeAddressClient(rows=[self.row()])
        assert await client.native_transfers_in_range(BLOCK, BLOCK + 1, set()) == []
        assert client.v1_calls == []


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
