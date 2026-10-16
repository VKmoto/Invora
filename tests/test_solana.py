"""Solana: адреса, изменение баланса токен-счетов и чтение по адресам.

Разбор здесь опирается на НАБЛЮДЕНИЕ, а не на предположение, и оба главных
решения продиктованы живыми данными:

  * сумма берётся из разницы `post - pre` по ИНДЕКСУ токен-счёта, а не по
    владельцу: у одного владельца бывает несколько счетов одной монеты, и
    складывать их «по владельцу» значило бы путать приход с переводом между
    своими же счетами;
  * отсутствие записи «до» — не ошибка. У первого перевода новому получателю
    токен-счёт создаётся в той же транзакции, и в `preTokenBalances` его нет
    вовсе. Проверено на живой транзакции USDC.

Отдельно проверяется то, что дороже всего в эксплуатации: одна нечитаемая
транзакция НЕ должна останавливать проход. Иначе курсор не сдвинется,
следующий проход упрётся в неё же, и матчер перестанет находить любые платежи.
"""

from __future__ import annotations

import base64
import json
from pathlib import Path

import httpx
import pytest

from invora.chains.base import ChainError, UnsupportedAddress
from invora.chains.solana import (
    USDC_MINT,
    USDT_MINT,
    SolanaClient,
    b58decode,
    b58encode,
    extract_memo,
    normalize_address,
    token_deltas,
    transfers_from_transaction,
)

FIXTURE = Path(__file__).parent / "fixtures" / "solana_mainnet_usdc.json"

#: Настоящий адрес из живой транзакции: получатель перевода USDC.
OWNER = "3Eg7WEuspHEjMUx7uUgRWYXg2wnykGCf9nK5UqpiZK7N"
SENDER = "BihwQLxdzKcPgDcj6avDsZubCHEtz5PZX9DmfncK3gE2"
OTHER = "9WzDXwBbmkg8ZTbNMqUxvQRAyrZzDsGYdLVL9zYtAWWM"


def balance(account_index: int, amount: int, *, owner: str = OWNER, mint: str = USDC_MINT):
    return {
        "accountIndex": account_index,
        "mint": mint,
        "owner": owner,
        "uiTokenAmount": {"amount": str(amount), "decimals": 6},
    }


def transaction(
    *,
    pre: list[dict] | None = None,
    post: list[dict] | None = None,
    err=None,
    slot: int = 100,
    signature: str = "sig",
    instructions: list[dict] | None = None,
) -> dict:
    return {
        "slot": slot,
        "meta": {"err": err, "preTokenBalances": pre or [], "postTokenBalances": post or []},
        "transaction": {
            "signatures": [signature],
            "message": {"instructions": instructions or []},
        },
    }


class TestBase58:
    def test_round_trip(self) -> None:
        payload = bytes(range(32))
        assert b58decode(b58encode(payload)) == payload

    def test_leading_zero_bytes_are_preserved(self) -> None:
        payload = b"\x00\x00" + bytes(range(30))
        assert b58decode(b58encode(payload)) == payload

    def test_invalid_character_rejected(self) -> None:
        # 0, O, I, l в base58 не используются — их легко перепутать с буквами.
        with pytest.raises(UnsupportedAddress):
            b58decode("0OIl")


class TestNormalizeAddress:
    def test_accepts_a_real_address(self) -> None:
        assert normalize_address(OWNER) == OWNER

    def test_strips_whitespace(self) -> None:
        assert normalize_address(f"  {OWNER}\n") == OWNER

    def test_rejects_wrong_length(self) -> None:
        with pytest.raises(UnsupportedAddress, match="32 байта"):
            normalize_address("abc")

    def test_rejects_empty(self) -> None:
        with pytest.raises(UnsupportedAddress):
            normalize_address("   ")

    def test_rejects_a_ton_style_address(self) -> None:
        """Адрес чужой сети не должен пройти проверку молча."""
        with pytest.raises(UnsupportedAddress):
            normalize_address("0:852443f8599fe6a5da34fe43049ac4e0beb3071bb2bfb56635ea9421287c283a")


class TestTokenDeltas:
    def test_failed_transaction_has_no_deltas(self) -> None:
        """Упавшая транзакция денег не двигала."""
        tx = transaction(post=[balance(1, 500)], err={"InstructionError": [0, "Custom"]})
        assert token_deltas(tx) == []

    def test_new_account_counts_as_incoming(self) -> None:
        """Счёта получателя нет в «до»: он создан этой же транзакцией."""
        tx = transaction(pre=[], post=[balance(1, 2262553)])
        deltas = token_deltas(tx)
        assert len(deltas) == 1
        assert deltas[0].delta == 2262553, "приход не распознан"
        assert deltas[0].owner == OWNER

    def test_delta_is_computed_per_account_index(self) -> None:
        """У владельца два счёта одной монеты: складывать их нельзя."""
        tx = transaction(
            pre=[balance(1, 1000), balance(2, 500)],
            post=[balance(1, 1500), balance(2, 0)],
        )
        deltas = {d.account_index: d.delta for d in token_deltas(tx)}
        assert deltas == {1: 500, 2: -500}

    def test_closed_account_is_a_negative_delta(self) -> None:
        """Закрытый счёт не попадает в «после», но обнуление — тоже движение."""
        tx = transaction(pre=[balance(1, 700), balance(2, 0)], post=[balance(2, 700)])
        deltas = {d.account_index: d.delta for d in token_deltas(tx)}
        assert deltas[1] == -700
        assert deltas[2] == 700


class TestTransfersFromTransaction:
    def test_incoming_transfer(self) -> None:
        tx = transaction(
            pre=[balance(9, 5000, owner=OTHER)],
            post=[balance(9, 0, owner=OTHER), balance(1, 5000)],
            slot=777,
            signature="abc",
        )
        events = transfers_from_transaction(tx, owner=OWNER, mints={USDC_MINT})
        assert len(events) == 1
        event = events[0]
        assert event.amount_raw == 5000
        assert event.to_address == OWNER
        assert event.from_address == OTHER, "отправитель не определён"
        assert event.block_number == 777
        assert event.contract == USDC_MINT

    def test_outgoing_transfer_is_not_ours(self) -> None:
        tx = transaction(pre=[balance(1, 5000)], post=[balance(1, 0)])
        assert transfers_from_transaction(tx, owner=OWNER, mints={USDC_MINT}) == []

    def test_foreign_mint_is_ignored(self) -> None:
        """Приход чужого токена оплатой не считается."""
        tx = transaction(post=[balance(1, 5000, mint="SomeOtherMintAddressForTests1111111111111")])
        assert transfers_from_transaction(tx, owner=OWNER, mints={USDC_MINT}) == []

    def test_other_owner_is_ignored(self) -> None:
        tx = transaction(post=[balance(1, 5000, owner=OTHER)])
        assert transfers_from_transaction(tx, owner=OWNER, mints={USDC_MINT}) == []

    def test_zero_delta_is_not_a_transfer(self) -> None:
        tx = transaction(pre=[balance(1, 500)], post=[balance(1, 500)])
        assert transfers_from_transaction(tx, owner=OWNER, mints={USDC_MINT}) == []

    def test_dedup_key_is_stable(self) -> None:
        """Ключ идемпотентности — пара (подпись, индекс счёта)."""
        tx = transaction(post=[balance(4, 900)], signature="signature-1")
        first = transfers_from_transaction(tx, owner=OWNER, mints={USDC_MINT})
        second = transfers_from_transaction(tx, owner=OWNER, mints={USDC_MINT})
        assert first[0].dedup_key == second[0].dedup_key == ("signature-1", 4)

    def test_memo_is_attached(self) -> None:
        """Комментарий к переводу доезжает: в Solana есть программа memo."""
        tx = transaction(
            post=[balance(1, 900)],
            instructions=[
                {"program": "spl-memo", "parsed": "Ref#ch35YTEYb"},
                {"program": "spl-token", "parsed": {"type": "transfer"}},
            ],
        )
        events = transfers_from_transaction(tx, owner=OWNER, mints={USDC_MINT})
        assert events[0].comment == "Ref#ch35YTEYb"

    def test_missing_memo_is_none(self) -> None:
        tx = transaction(post=[balance(1, 900)])
        assert transfers_from_transaction(tx, owner=OWNER, mints={USDC_MINT})[0].comment is None

    def test_empty_memo_is_ignored(self) -> None:
        tx = transaction(
            post=[balance(1, 900)],
            instructions=[{"program": "spl-memo", "parsed": "   "}],
        )
        assert extract_memo(tx) is None

    def test_broken_transaction_yields_nothing(self) -> None:
        assert transfers_from_transaction({"slot": None}, owner=OWNER, mints={USDC_MINT}) == []


@pytest.fixture(scope="module")
def fixture() -> dict:
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


class TestRealFixture:
    """Разбор настоящих транзакций главной сети Solana."""

    def test_fixture_has_records(self, fixture) -> None:
        assert len(fixture["records"]) == len(fixture["expected"]) >= 3

    def test_decoding_matches_expectations(self, fixture) -> None:
        for record, want in zip(fixture["records"], fixture["expected"], strict=True):
            events = transfers_from_transaction(
                record, owner=want["to_address"], mints={want["contract"]}
            )
            assert events, f"перевод не найден в транзакции {want['tx_hash'][:12]}…"
            event = next(e for e in events if e.tx_hash == want["tx_hash"])
            assert event.amount_raw == int(want["amount_raw"])
            assert event.to_address == want["to_address"]
            assert event.contract == want["contract"]
            assert event.block_number == want["block_number"]
            assert event.log_index == want["log_index"]

    def test_records_are_real_transactions(self, fixture) -> None:
        """В фикстуре лежат транзакции, а не выдуманные словари."""
        for record in fixture["records"]:
            assert isinstance(record.get("slot"), int)
            assert record["transaction"]["signatures"][0]
            assert "meta" in record


def rpc_response(result) -> httpx.Response:
    return httpx.Response(200, json={"jsonrpc": "2.0", "id": 1, "result": result})


class TestClient:
    @staticmethod
    def make_client(handler, **kwargs) -> SolanaClient:
        kwargs.setdefault("overlap_slots", 0)
        return SolanaClient(
            ["https://rpc.example.tech"], transport=httpx.MockTransport(handler), **kwargs
        )

    async def test_latest_block_is_a_slot(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            return rpc_response(456_864_598)

        assert await self.make_client(handler).latest_block() == 456_864_598

    async def test_native_balance_is_read_from_the_context_object(self) -> None:
        """`getBalance` отвечает `{context, value}`, а не числом.

        Проверка «целое ли это» без разбора объекта означала бы, что баланс
        монеты сети ВСЕГДА читается как ноль: кошелёк с SOL выглядел бы пустым.
        Ошибка жила в коде и была видна только на живой сети — тест на неё
        появился после того, как её нашла комплексная проверка.
        """

        def handler(request: httpx.Request) -> httpx.Response:
            body = json.loads(request.content)
            if body["method"] == "getBalance":
                return rpc_response({"context": {"slot": 1}, "value": 297_512_123})
            if body["method"] == "getTokenAccountsByOwner":
                return rpc_response({"context": {"slot": 1}, "value": []})
            raise AssertionError(body["method"])

        rows = await self.make_client(handler).balances({OWNER})

        native = rows[0].balances[0]
        assert native.amount_raw == 297_512_123, "баланс монеты сети прочитан неверно"
        assert native.symbol == "SOL"
        assert rows[0].error is None

    async def test_zero_balance_token_is_still_shown(self) -> None:
        """Токен с нулём показывается: это актив, который мы принимаем.

        Найдено на живом использовании. Раньше строка токена с нулём
        пряталась, и на свежем адресе приёма было видно только «0 SOL» —
        владелец решил, что сервис принимает монету сети, а не USDT, которым
        мы на самом деле торгуем.
        """

        def handler(request: httpx.Request) -> httpx.Response:
            body = json.loads(request.content)
            if body["method"] == "getBalance":
                return rpc_response({"context": {"slot": 1}, "value": 0})
            if body["method"] == "getTokenAccountsByOwner":
                return rpc_response({"context": {"slot": 1}, "value": []})
            raise AssertionError(body["method"])

        rows = await self.make_client(handler).balances(
            {OWNER}, tokens=[(USDC_MINT, "USDC", 6)]
        )

        assert [item.symbol for item in rows[0].balances] == ["SOL", "USDC"]
        assert rows[0].balances[1].amount_raw == 0
        assert rows[0].error is None

    async def test_absent_native_balance_is_an_error_not_zero(self) -> None:
        """Отсутствие ответа — это «не прочитано», а не пустой кошелёк."""

        def handler(request: httpx.Request) -> httpx.Response:
            body = json.loads(request.content)
            if body["method"] == "getBalance":
                return rpc_response({"context": {"slot": 1}})
            if body["method"] == "getTokenAccountsByOwner":
                return rpc_response({"context": {"slot": 1}, "value": []})
            raise AssertionError(body["method"])

        rows = await self.make_client(handler).balances({OWNER})

        assert rows[0].error and "монета сети" in rows[0].error
        assert all(item.contract for item in rows[0].balances), "ноль выдан за правду"

    async def test_block_hash_is_always_none(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:  # pragma: no cover
            raise AssertionError("запрос не нужен")

        assert await self.make_client(handler).block_hash(1) is None

    async def test_transfer_is_found_by_address(self) -> None:
        signature = "5" * 64
        seen: list[str] = []

        def handler(request: httpx.Request) -> httpx.Response:
            body = json.loads(request.content)
            seen.append(body["method"])
            if body["method"] == "getSignaturesForAddress":
                return rpc_response([{"signature": signature, "slot": 100, "err": None}])
            if body["method"] == "getTransaction":
                return rpc_response(
                    transaction(
                        post=[balance(1, 4242)], slot=100, signature=signature
                    )
                )
            raise AssertionError(body["method"])

        client = self.make_client(handler)
        result = await client.transfers_in_range(100, 101, {OWNER})

        assert result.complete is True
        assert result.last_block == 101
        assert [e.amount_raw for e in result.events] == [4242]
        assert seen[0] == "getSignaturesForAddress"

    async def test_out_of_window_slots_are_skipped(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            body = json.loads(request.content)
            if body["method"] == "getSignaturesForAddress":
                return rpc_response(
                    [
                        {"signature": "a" * 64, "slot": 500, "err": None},  # выше окна
                        {"signature": "b" * 64, "slot": 100, "err": None},  # в окне
                        {"signature": "c" * 64, "slot": 10, "err": None},   # ниже окна
                    ]
                )
            return rpc_response(transaction(post=[balance(1, 7)], slot=100, signature="b" * 64))

        result = await self.make_client(handler).transfers_in_range(100, 200, {OWNER})
        assert [e.tx_hash for e in result.events] == ["b" * 64]

    async def test_failed_transaction_is_skipped_without_requests(self) -> None:
        calls: list[str] = []

        def handler(request: httpx.Request) -> httpx.Response:
            body = json.loads(request.content)
            calls.append(body["method"])
            return rpc_response([{"signature": "d" * 64, "slot": 100, "err": {"x": 1}}])

        result = await self.make_client(handler).transfers_in_range(100, 200, {OWNER})
        assert result.events == []
        assert "getTransaction" not in calls, "упавшая транзакция запрашивалась зря"

    async def test_unreadable_transaction_does_not_stop_the_pass(self) -> None:
        """Одна нечитаемая транзакция не должна останавливать весь проход.

        Если прервать проход, курсор не сдвинется, следующий проход упрётся
        в ту же транзакцию, и матчер перестанет находить ЛЮБЫЕ платежи.
        Потерять один перевод хуже, чем потерять все.
        """
        good = "f" * 64

        def handler(request: httpx.Request) -> httpx.Response:
            body = json.loads(request.content)
            if body["method"] == "getSignaturesForAddress":
                return rpc_response(
                    [
                        {"signature": "e" * 64, "slot": 200, "err": None},
                        {"signature": good, "slot": 150, "err": None},
                    ]
                )
            if body["params"][0] == "e" * 64:
                return httpx.Response(
                    200,
                    json={
                        "jsonrpc": "2.0",
                        "id": 1,
                        "error": {"code": -32015, "message": "версия не поддерживается"},
                    },
                )
            return rpc_response(transaction(post=[balance(1, 55)], slot=150, signature=good))

        result = await self.make_client(handler).transfers_in_range(100, 200, {OWNER})

        assert result.complete is True, "проход прерван из-за одной транзакции"
        assert result.last_block == 200
        assert [e.amount_raw for e in result.events] == [55], "следующий перевод потерян"

    async def test_rpc_error_marks_the_pass_incomplete(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(503, text="unavailable")

        result = await self.make_client(handler, attempts=1).transfers_in_range(
            100, 200, {OWNER}
        )
        assert result.complete is False
        assert result.last_block == 99, "курсор сдвинулся по непрочитанному диапазону"
        assert result.error

    async def test_empty_addresses_make_no_requests(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:  # pragma: no cover
            raise AssertionError("запросов быть не должно")

        result = await self.make_client(handler).transfers_in_range(1, 100, set())
        assert result.events == []
        assert result.last_block == 0

    async def test_reversed_range_makes_no_requests(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:  # pragma: no cover
            raise AssertionError("запросов быть не должно")

        result = await self.make_client(handler).transfers_in_range(200, 100, {OWNER})
        assert result.last_block == 199

    async def test_overlap_window_is_used(self) -> None:
        """Окно идёт позади курсора: список подписей пополняется с задержкой."""
        def handler(request: httpx.Request) -> httpx.Response:
            body = json.loads(request.content)
            if body["method"] == "getSignaturesForAddress":
                return rpc_response(
                    [{"signature": "a" * 64, "slot": 450, "err": None}]
                )
            return rpc_response(transaction(post=[balance(1, 3)], slot=450, signature="a" * 64))

        client = self.make_client(handler, overlap_slots=200)
        result = await client.transfers_in_range(500, 600, {OWNER})
        assert [e.amount_raw for e in result.events] == [3], (
            "перевод, появившийся в списке с опозданием, потерян"
        )

    async def test_transaction_is_cached_between_passes(self) -> None:
        calls: list[str] = []

        def handler(request: httpx.Request) -> httpx.Response:
            body = json.loads(request.content)
            calls.append(body["method"])
            if body["method"] == "getSignaturesForAddress":
                return rpc_response([{"signature": "a" * 64, "slot": 100, "err": None}])
            return rpc_response(transaction(post=[balance(1, 3)], slot=100, signature="a" * 64))

        client = self.make_client(handler)
        await client.transfers_in_range(100, 200, {OWNER})
        first = calls.count("getTransaction")
        await client.transfers_in_range(100, 200, {OWNER})
        assert calls.count("getTransaction") == first, "транзакция запрошена повторно"

    def test_supported_tx_version_is_one(self) -> None:
        """Версия 0 не проходит: в цепи есть транзакции версии 1."""
        assert SolanaClient.SUPPORTED_TX_VERSION == 1

    async def test_construction_rejects_empty_rpc(self) -> None:
        with pytest.raises(ChainError):
            SolanaClient([])


class TestMints:
    def test_both_registry_mints_are_known(self) -> None:
        from invora.core.assets import SOLANA_USDC, SOLANA_USDT

        assert SOLANA_USDC.contract == USDC_MINT
        assert SOLANA_USDT.contract == USDT_MINT

    def test_base64_signature_is_not_used_as_a_hash(self) -> None:
        """Подпись Solana — base58, а не base64: их легко перепутать."""
        signature = base64.b64encode(b"\x01" * 64).decode()
        with pytest.raises(UnsupportedAddress):
            normalize_address(signature)
