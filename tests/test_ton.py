"""Тесты адаптера TON.

Проверяется то, чего нет в других сетях и что поэтому нельзя проверить
«по аналогии»:

  * две формы адреса и контрольная сумма friendly-формы. Без неё опечатка
    превратилась бы в другой корректный адрес, и платёж ушёл бы не туда;
  * комментарий к переводу — родной для TON способ связать платёж с заказом;
  * время вместо высоты блока: переводы запрашиваются за интервал времени;
  * отменённые переводы: `transaction_aborted` означает, что транзакция
    не применилась, и засчитывать её нельзя.

Фикстура снята с живой сети, поэтому формат проверяется настоящий.
"""

from __future__ import annotations

import base64
import json
from pathlib import Path

import httpx
import pytest

from invora.chains.base import ChainError, UnsupportedAddress
from invora.chains.ton import (
    TON_USDT_MASTER,
    TonClient,
    decode_jetton_transfer,
    normalize_address,
    parse_friendly,
    parse_raw,
    to_friendly,
)

FIXTURE = Path(__file__).parent / "fixtures" / "ton_mainnet_usdt.json"

#: Настоящий контракт USDT в TON в friendly-форме.
USDT_FRIENDLY = "EQCxE6mUtQJKFnGfaROTKOt1lZbDiiX1kCixRv7Nw2Id_sDs"
#: Другой настоящий адрес: нужен там, где важно, что адреса различаются.
OTHER_RAW = "0:852443f8599fe6a5da34fe43049ac4e0beb3071bb2bfb56635ea9421287c283a"


@pytest.fixture(scope="module")
def captured() -> dict:
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


class TestAddressForms:
    def test_friendly_parses_to_raw(self) -> None:
        assert parse_friendly(USDT_FRIENDLY) == TON_USDT_MASTER

    def test_raw_to_friendly_round_trip(self) -> None:
        assert to_friendly(TON_USDT_MASTER) == USDT_FRIENDLY

    def test_normalize_accepts_both_forms(self) -> None:
        assert normalize_address(USDT_FRIENDLY) == TON_USDT_MASTER
        assert normalize_address(TON_USDT_MASTER) == TON_USDT_MASTER

    def test_hex_case_does_not_matter(self) -> None:
        assert normalize_address(TON_USDT_MASTER.upper()) == TON_USDT_MASTER
        assert parse_raw(TON_USDT_MASTER.upper()) == TON_USDT_MASTER

    def test_surrounding_spaces_ignored(self) -> None:
        assert normalize_address(f"  {USDT_FRIENDLY}  ") == TON_USDT_MASTER

    def test_corrupted_checksum_rejected(self) -> None:
        """Опечатка не должна превращаться в другой корректный адрес."""
        broken = ("B" if USDT_FRIENDLY[0] != "B" else "C") + USDT_FRIENDLY[1:]
        with pytest.raises(UnsupportedAddress, match="контрольная сумма"):
            parse_friendly(broken)

    @pytest.mark.parametrize(
        "bad",
        [
            "",
            "EQCxE6mUtQJKFnGfaROTKOt1lZbDiiX1kCixRv7Nw2Id_sD",  # короче на символ
            "не-адрес",
            "0:zzzz",
            "0:" + "a" * 63,
            "999:" + "a" * 64,
            "0:" + "a" * 65,
        ],
    )
    def test_invalid_addresses_rejected(self, bad: str) -> None:
        with pytest.raises(UnsupportedAddress):
            normalize_address(bad)

    def test_non_string_rejected(self) -> None:
        with pytest.raises(UnsupportedAddress):
            normalize_address(None)  # type: ignore[arg-type]

    @pytest.mark.parametrize("bounceable", [True, False])
    @pytest.mark.parametrize("testnet", [True, False])
    def test_all_friendly_variants_map_to_one_raw(
        self, bounceable: bool, testnet: bool
    ) -> None:
        """Четыре варианта записи одного адреса обязаны совпасть при сверке."""
        friendly = to_friendly(TON_USDT_MASTER, bounceable=bounceable, testnet=testnet)
        assert normalize_address(friendly) == TON_USDT_MASTER

    def test_variants_are_textually_different(self) -> None:
        """Иначе тест выше ничего не проверял бы."""
        main = to_friendly(TON_USDT_MASTER, bounceable=True)
        other = to_friendly(TON_USDT_MASTER, bounceable=False)
        assert main != other
        assert main != to_friendly(TON_USDT_MASTER, testnet=True)

    def test_masterchain_workchain(self) -> None:
        """Отрицательный workchain (-1) должен разбираться и собираться."""
        raw = "-1:" + "a" * 64
        assert parse_raw(raw) == raw
        assert normalize_address(to_friendly(raw)) == raw


class TestRealFixture:
    def test_captured_from_mainnet(self, captured: dict) -> None:
        assert captured["captured_from"] == "ton-mainnet"
        assert captured["records"], "фикстура пуста"

    def test_addresses_are_raw_form(self, captured: dict) -> None:
        """Индексатор отдаёт raw: `workchain:hex`, а не friendly."""
        for row in captured["records"]:
            assert ":" in row["destination"]
            assert len(row["destination"].split(":")[1]) == 64

    def test_amounts_are_strings(self, captured: dict) -> None:
        """Сумма приходит строкой: большие числа в JSON не влезают в число."""
        for row in captured["records"]:
            assert isinstance(row["amount"], str)

    def test_all_records_decode(self, captured: dict) -> None:
        for row in captured["records"]:
            assert decode_jetton_transfer(row, expected_master=TON_USDT_MASTER) is not None

    def test_decoded_values_match_capture(self, captured: dict) -> None:
        got = {}
        for row in captured["records"]:
            event = decode_jetton_transfer(row, expected_master=TON_USDT_MASTER)
            assert event is not None
            got[event.tx_hash] = event
        for expected in captured["expected"]:
            event = got.get(expected["tx_hash"])
            assert event is not None, f"перевод {expected['tx_hash'][:12]}… не разобран"
            assert str(event.amount_raw) == expected["amount_raw"]
            assert event.from_address == expected["from_address"]
            assert event.to_address == expected["to_address"]
            assert event.contract == expected["contract"]
            assert event.block_number == expected["block_number"]

    def test_comments_from_real_transfers(self, captured: dict) -> None:
        """Комментарий — родной для TON способ связать платёж с заказом."""
        assert captured["commented_records"], "в фикстуре нет переводов с комментарием"
        for row, expected in zip(
            captured["commented_records"], captured["commented_expected"], strict=True
        ):
            event = decode_jetton_transfer(row, expected_master=TON_USDT_MASTER)
            assert event is not None
            assert event.comment == expected["comment"]
            assert event.comment, "комментарий потерялся"

    def test_comment_is_plain_text(self, captured: dict) -> None:
        """Комментарий должен быть читаемым текстом, а не остатком base64."""
        for expected in captured["commented_expected"]:
            comment = expected["comment"]
            assert " " in comment, f"комментарий не похож на текст: {comment!r}"


class TestDecodingRules:
    def make_record(self, **overrides) -> dict:
        base = {
            "query_id": "0",
            "source": OTHER_RAW,
            "destination": "0:" + "1" * 64,
            "amount": "1500000",
            "jetton_master": TON_USDT_MASTER,
            "transaction_hash": base64.b64encode(b"\x01" * 32).decode(),
            "transaction_lt": "109886780000016",
            "transaction_now": 1791971930,
            "transaction_aborted": False,
        }
        base.update(overrides)
        return base

    def test_aborted_transfer_skipped(self) -> None:
        """Транзакция не применилась — засчитывать её как платёж нельзя."""
        assert decode_jetton_transfer(self.make_record(transaction_aborted=True)) is None

    @pytest.mark.parametrize("amount", ["0", "-1", "", "не число"])
    def test_non_positive_or_broken_amount_skipped(self, amount: str) -> None:
        assert decode_jetton_transfer(self.make_record(amount=amount)) is None

    def test_foreign_master_skipped(self) -> None:
        record = self.make_record(jetton_master=OTHER_RAW)
        assert decode_jetton_transfer(record, expected_master=TON_USDT_MASTER) is None

    def test_any_master_accepted_without_expectation(self) -> None:
        record = self.make_record(jetton_master=OTHER_RAW)
        assert decode_jetton_transfer(record) is not None

    def test_missing_hash_skipped(self) -> None:
        assert decode_jetton_transfer(self.make_record(transaction_hash="")) is None

    def test_broken_destination_skipped(self) -> None:
        assert decode_jetton_transfer(self.make_record(destination="мусор")) is None

    def test_tx_hash_is_hex(self) -> None:
        event = decode_jetton_transfer(self.make_record())
        assert event is not None
        assert len(event.tx_hash) == 64
        assert all(c in "0123456789abcdef" for c in event.tx_hash)

    def test_log_index_is_zero(self) -> None:
        """В TON одна транзакция несёт один перевод, индекса лога не бывает."""
        event = decode_jetton_transfer(self.make_record())
        assert event is not None
        assert event.log_index == 0
        assert event.dedup_key == (event.tx_hash, 0)

    def test_block_hash_is_absent(self) -> None:
        """Реоргов после финализации в TON нет, проверять нечего."""
        event = decode_jetton_transfer(self.make_record())
        assert event is not None
        assert event.block_hash is None

    @pytest.mark.parametrize(
        "payload",
        [None, {}, {"comment": ""}, {"comment": "   "}, {"@type": "text_comment"}, "строка"],
    )
    def test_absent_or_empty_comment(self, payload) -> None:
        event = decode_jetton_transfer(self.make_record(decoded_forward_payload=payload))
        assert event is not None
        assert event.comment is None

    def test_comment_is_stripped(self) -> None:
        record = self.make_record(
            decoded_forward_payload={"@type": "text_comment", "comment": "  inv_42  "}
        )
        event = decode_jetton_transfer(record)
        assert event is not None
        assert event.comment == "inv_42"

    def test_not_a_dict(self) -> None:
        assert decode_jetton_transfer("мусор") is None  # type: ignore[arg-type]


class TestClient:
    @staticmethod
    def make_client(handler, **kwargs) -> TonClient:
        # Перекрытие окна выключено по умолчанию: большинство тестов проверяют
        # передачу границ диапазона, а перекрытие их сдвигает. Проверки самого
        # перекрытия задают его явно.
        kwargs.setdefault("overlap_seconds", 0)
        return TonClient(
            "https://ton.example.tech/api/v3",
            transport=httpx.MockTransport(handler),
            **kwargs,
        )

    async def test_latest_block_is_masterchain_time(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            assert "masterchainInfo" in str(request.url)
            return httpx.Response(200, json={"last": {"seqno": 98950909, "gen_utime": 1791971929}})

        assert await self.make_client(handler).latest_block() == 1791971929

    async def test_latest_block_rejects_broken_response(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, json={"last": {}})

        with pytest.raises(ChainError):
            await self.make_client(handler).latest_block()

    async def test_block_hash_is_always_none(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:  # pragma: no cover
            raise AssertionError("запрос не нужен")

        assert await self.make_client(handler).block_hash(1) is None

    async def test_empty_addresses_make_no_request(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:  # pragma: no cover
            raise AssertionError("запросов быть не должно")

        result = await self.make_client(handler).transfers_in_range(100, 200, set())
        assert result.events == []
        assert result.last_block == 99

    async def test_reversed_range_makes_no_request(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:  # pragma: no cover
            raise AssertionError("запросов быть не должно")

        result = await self.make_client(handler).transfers_in_range(200, 100, {OTHER_RAW})
        assert result.last_block == 199

    async def test_outgoing_transfers_are_filtered(self) -> None:
        """Индексатор отдаёт и исходящие: получатель обязан совпасть."""
        target = "0:" + "1" * 64
        other = "0:" + "2" * 64
        rows = [
            {
                "source": target,
                "destination": other,
                "amount": "500",
                "jetton_master": TON_USDT_MASTER,
                "transaction_hash": base64.b64encode(b"\x02" * 32).decode(),
                "transaction_now": 150,
                "transaction_aborted": False,
            },
            {
                "source": other,
                "destination": target,
                "amount": "700",
                "jetton_master": TON_USDT_MASTER,
                "transaction_hash": base64.b64encode(b"\x03" * 32).decode(),
                "transaction_now": 160,
                "transaction_aborted": False,
            },
        ]

        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, json={"jetton_transfers": rows})

        result = await self.make_client(handler).transfers_in_range(100, 200, {target})
        assert [e.amount_raw for e in result.events] == [700]
        assert result.complete is True
        assert result.last_block == 200

    async def test_pagination_collects_all_pages(self) -> None:
        target = "0:" + "1" * 64
        page_size = 2
        pages = [
            [
                {
                    "destination": target,
                    "source": OTHER_RAW,
                    "amount": str(100 + index),
                    "jetton_master": TON_USDT_MASTER,
                    "transaction_hash": base64.b64encode(bytes([index]) * 32).decode(),
                    "transaction_now": 150,
                }
                for index in range(page_size)
            ],
            [
                {
                    "destination": target,
                    "source": OTHER_RAW,
                    "amount": "999",
                    "jetton_master": TON_USDT_MASTER,
                    "transaction_hash": base64.b64encode(b"\xff" * 32).decode(),
                    "transaction_now": 155,
                }
            ],
        ]
        offsets: list[str] = []

        def handler(request: httpx.Request) -> httpx.Response:
            offset = dict(request.url.params).get("offset", "0")
            offsets.append(offset)
            index = int(offset) // page_size
            return httpx.Response(
                200, json={"jetton_transfers": pages[index] if index < len(pages) else []}
            )

        result = await self.make_client(handler, page_size=page_size).transfers_in_range(
            100, 200, {target}
        )
        assert len(result.events) == 3
        assert offsets == ["0", "2"]

    async def test_transport_error_marks_incomplete(self) -> None:
        """Курсор не должен двигаться за то, что не прочитано."""

        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(500, text="ошибка")

        result = await self.make_client(handler).transfers_in_range(100, 200, {OTHER_RAW})
        assert result.complete is False
        assert result.last_block == 99, "курсор не должен перескочить непрочитанное"
        assert result.error

    async def test_api_error_body_marks_incomplete(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, json={"error": "rate limit"})

        result = await self.make_client(handler).transfers_in_range(100, 200, {OTHER_RAW})
        assert result.complete is False
        assert "rate limit" in (result.error or "")

    async def test_time_range_is_passed_to_api(self) -> None:
        seen: list[dict] = []

        def handler(request: httpx.Request) -> httpx.Response:
            seen.append(dict(request.url.params))
            return httpx.Response(200, json={"jetton_transfers": []})

        await self.make_client(handler).transfers_in_range(111, 222, {OTHER_RAW})
        assert seen
        assert seen[0]["start_utime"] == "111"
        assert seen[0]["end_utime"] == "222"
        assert seen[0]["jetton_master"] == TON_USDT_MASTER

    async def test_overlap_extends_the_window_backwards(self) -> None:
        """Индекс наполняется с задержкой, поэтому окно идёт позади курсора.

        Без этого перевод, попавший в индекс после того, как курсор прошёл его
        время, не нашёлся бы никогда — та же ошибка, что была у Tron.
        """
        seen: list[dict] = []

        def handler(request: httpx.Request) -> httpx.Response:
            seen.append(dict(request.url.params))
            return httpx.Response(200, json={"jetton_transfers": []})

        client = self.make_client(handler, overlap_seconds=600)
        await client.transfers_in_range(1_000, 2_000, {OTHER_RAW})

        assert seen[0]["start_utime"] == "400"
        assert seen[0]["end_utime"] == "2000"

    async def test_overlap_never_goes_below_zero(self) -> None:
        seen: list[dict] = []

        def handler(request: httpx.Request) -> httpx.Response:
            seen.append(dict(request.url.params))
            return httpx.Response(200, json={"jetton_transfers": []})

        client = self.make_client(handler, overlap_seconds=10_000)
        await client.transfers_in_range(100, 200, {OTHER_RAW})

        assert seen[0]["start_utime"] == "0"

    async def test_duplicate_records_are_deduplicated(self) -> None:
        target = "0:" + "1" * 64
        row = {
            "destination": target,
            "source": OTHER_RAW,
            "amount": "500",
            "jetton_master": TON_USDT_MASTER,
            "transaction_hash": base64.b64encode(b"\x09" * 32).decode(),
            "transaction_now": 150,
        }

        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, json={"jetton_transfers": [row, row]})

        result = await self.make_client(handler).transfers_in_range(100, 200, {target})
        assert len(result.events) == 1

    def test_normalize_address_method(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:  # pragma: no cover
            raise AssertionError("запрос не нужен")

        client = self.make_client(handler)
        assert client.normalize_address(USDT_FRIENDLY) == TON_USDT_MASTER

    def test_network_name(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:  # pragma: no cover
            raise AssertionError

        assert self.make_client(handler).network == "ton"
