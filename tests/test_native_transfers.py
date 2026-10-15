"""Переводы монет сети: их замечают все четыре адаптера.

ЗАЧЕМ ЭТО. Платить монетой сети мы не умеем: в реестре активов такого
контракта нет. Но плательщик может перепутать и отправить TRX, BNB, TON или
SOL вместо токена — и тогда деньги уходят на адрес приёма, а сервис молчит.
Молчание тут опаснее самой ошибки: продавец видит «деньги не пришли», хотя
деньги пришли, а вернуть их нельзя — ключей у нас нет.

На живом платеже так и произошло с TRX, поэтому у Tron такое умение было
с самого начала, а у остальных трёх сетей его не было. Здесь проверяется,
что теперь оно есть у всех и что оно не приносит ложных срабатываний.
"""

from __future__ import annotations

import base64
from datetime import datetime, timezone

import httpx
import pytest

from invora.chains.base import NATIVE_CONTRACT, NATIVE_LOG_INDEX
from invora.chains.evm import EvmClient
from invora.chains.solana import (
    native_transfers_from_transaction,
)
from invora.chains.ton import decode_native_transfer

#: Адреса приёма: по одному на сеть, в канонической форме.
BSC_OUR = "0x" + "22" * 20
BSC_USDT = "0x55d398326f99059ff775485246999027b3197955"
SOL_OUR = "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v"
SOL_SENDER = "Es9vMFrzaCERmJfrF4H2FYD4KCoNkY11McCe8BenwNYB"
TON_OUR = "0:" + "ab" * 32
TON_SENDER = "0:" + "cd" * 32


def sol_transaction(
    *,
    received: int = 0,
    token_to_us: int = 0,
    err: object = None,
    slot: int = 100,
) -> dict:
    """Транзакция Solana: приход монеты сети и (или) токена на наш адрес."""
    keys = [{"pubkey": SOL_SENDER}, {"pubkey": SOL_OUR}]
    before = [3_000_000_000, 1_000_000]
    after = [3_000_000_000 - received - 5_000, 1_000_000 + received]

    tokens_before: list[dict] = []
    tokens_after: list[dict] = []
    if token_to_us:
        tokens_after.append(
            {
                "accountIndex": 1,
                "mint": SOL_OUR,
                "owner": SOL_OUR,
                "uiTokenAmount": {"amount": str(token_to_us)},
            }
        )

    return {
        "slot": slot,
        "transaction": {"signatures": ["5" * 64], "message": {"accountKeys": keys}},
        "meta": {
            "err": err,
            "preBalances": before,
            "postBalances": after,
            "preTokenBalances": tokens_before,
            "postTokenBalances": tokens_after,
        },
    }


class TestSolanaNative:
    """Solana: разница балансов вместо журналов событий."""

    def test_plain_coin_transfer_is_found(self) -> None:
        """Отправка SOL вместо USDT — ровно тот случай, ради которого всё это."""
        events = native_transfers_from_transaction(
            sol_transaction(received=1_500_000_000), owner=SOL_OUR
        )

        assert len(events) == 1
        event = events[0]
        assert event.contract == NATIVE_CONTRACT
        assert event.to_address == SOL_OUR
        assert event.from_address == SOL_SENDER
        assert event.amount_raw == 1_500_000_000
        assert event.block_number == 100
        # Минус единица: настоящие индексы счетов начинаются с нуля.
        assert event.log_index == NATIVE_LOG_INDEX

    def test_token_payment_with_rent_is_not_reported(self) -> None:
        """Аренда токен-счёта — не ошибочный платёж.

        Когда на наш адрес ВПЕРВЫЕ приходит токен, сеть создаёт для него
        токен-счёт и кладёт туда несколько тысячных SOL. Это тоже поступление
        монеты сети, и принимать его за «прислали SOL вместо USDT» значило бы
        шуметь на каждом первом платеже.
        """
        events = native_transfers_from_transaction(
            sol_transaction(received=2_039_280, token_to_us=10_000_000), owner=SOL_OUR
        )
        assert events == []

    def test_failed_transaction_is_ignored(self) -> None:
        events = native_transfers_from_transaction(
            sol_transaction(received=1_000_000_000, err={"InstructionError": [0, 1]}),
            owner=SOL_OUR,
        )
        assert events == []

    def test_transfer_to_someone_else_is_ignored(self) -> None:
        """Индексатор отдаёт историю адреса целиком, включая исходящие."""
        events = native_transfers_from_transaction(
            sol_transaction(received=0), owner=SOL_OUR
        )
        assert events == []


def ton_record(
    *,
    destination: str = TON_OUR,
    value: str = "1000000000",
    opcode: int | None = 0,
    comment: str | None = None,
) -> dict:
    """Запись истории переводов TON в том виде, в каком её отдаёт индексатор."""
    content: dict = {"@type": "msg.dataText"}
    if comment is not None:
        content["text"] = base64.b64encode(comment.encode("utf-8")).decode()
    message: dict = {
        "source": TON_SENDER,
        "destination": destination,
        "value": value,
        "message_content": content,
    }
    if opcode is not None:
        message["opcode"] = opcode
    return {
        "hash": base64.b64encode(bytes.fromhex("ab" * 32)).decode(),
        "now": 1_700_000_000,
        "in_msg": message,
    }


class TestTonNative:
    """TON: у перевода монеты комментарий лежит не там, где у jetton."""

    def test_plain_transfer_is_found(self) -> None:
        event = decode_native_transfer(ton_record(), owner=TON_OUR)

        assert event is not None
        assert event.contract == NATIVE_CONTRACT
        assert event.amount_raw == 1_000_000_000
        assert event.to_address == TON_OUR
        assert event.from_address == TON_SENDER
        assert event.block_number == 1_700_000_000
        # Хеш индексатор отдаёт в base64, а мы храним hex.
        assert event.tx_hash == "ab" * 32

    def test_comment_is_decoded(self) -> None:
        """Номер счёта, написанный в комментарии, — подсказка для привязки."""
        event = decode_native_transfer(
            ton_record(comment="заказ C8Ow-aj5"), owner=TON_OUR
        )
        assert event is not None
        assert event.comment == "заказ C8Ow-aj5"

    def test_jetton_notification_is_not_a_payment(self) -> None:
        """Сообщение с ненулевым опкодом — вызов контракта, а не платёж.

        Именно так выглядит уведомление о переводе jetton: вместе с токеном
        на адрес приходит немного TON на комиссию.
        """
        record = ton_record(opcode=0x7362D09C)
        assert decode_native_transfer(record, owner=TON_OUR) is None

    def test_foreign_destination_is_ignored(self) -> None:
        record = ton_record(destination=TON_SENDER)
        assert decode_native_transfer(record, owner=TON_OUR) is None

    def test_zero_value_is_ignored(self) -> None:
        assert decode_native_transfer(ton_record(value="0"), owner=TON_OUR) is None

    def test_broken_message_does_not_raise(self) -> None:
        """Неразобранный перевод — не повод уронить проход."""
        assert decode_native_transfer({}, owner=TON_OUR) is None
        assert decode_native_transfer({"in_msg": "нет"}, owner=TON_OUR) is None
        assert decode_native_transfer(ton_record(value="не число"), owner=TON_OUR) is None


class TestEvmNative:
    """BSC: журналов у перевода монеты нет, поэтому читаются блоки целиком."""

    @staticmethod
    def _client(handler) -> EvmClient:
        return EvmClient(
            ["https://rpc.example"],
            network="bsc",
            contracts={BSC_USDT},
            transport=httpx.MockTransport(handler),
            native_scan_blocks=3,
        )

    @staticmethod
    def _block(number: int, transactions: list[dict]) -> dict:
        return {
            "jsonrpc": "2.0",
            "id": 1,
            "result": {
                "number": hex(number),
                "hash": "0x" + f"{number:064x}",
                "transactions": transactions,
            },
        }

    async def test_coin_transfer_is_found(self) -> None:
        asked: list[int] = []

        def handler(request: httpx.Request) -> httpx.Response:
            body = __import__("json").loads(request.content)
            assert body["method"] == "eth_getBlockByNumber"
            number = int(body["params"][0], 16)
            asked.append(number)
            # Перевод только в последнем блоке: в предыдущих его нет, и это
            # тоже часть проверки — пустой блок не должен ничего порождать.
            transactions = (
                [
                    {
                        "hash": "0x" + "11" * 32,
                        "from": "0x" + "aa" * 20,
                        "to": BSC_OUR,
                        "value": hex(10**18),
                    },
                    # Перевод токена: монеты сети тут нет.
                    {
                        "hash": "0x" + "22" * 32,
                        "from": "0x" + "bb" * 20,
                        "to": BSC_USDT,
                        "value": "0x0",
                    },
                ]
                if number == 12
                else []
            )
            return httpx.Response(200, json=self._block(number, transactions))

        events = await self._client(handler).native_transfers_in_range(
            10, 12, {BSC_OUR}
        )

        assert [event.amount_raw for event in events] == [10**18]
        assert events[0].contract == NATIVE_CONTRACT
        assert events[0].log_index == NATIVE_LOG_INDEX
        assert events[0].block_number == 12
        # Просмотрен только хвост диапазона: 12, 11 и 10 — все три, потому что
        # окно как раз три блока.
        assert sorted(asked) == [10, 11, 12]

    async def test_window_is_bounded(self) -> None:
        """Читаются блоки целиком, поэтому окно ограничено.

        Без ограничения поиск монет стоил бы запроса на каждый блок диапазона
        — на публичном узле это неприемлемо.
        """
        asked: list[int] = []

        def handler(request: httpx.Request) -> httpx.Response:
            body = __import__("json").loads(request.content)
            number = int(body["params"][0], 16)
            asked.append(number)
            return httpx.Response(200, json=self._block(number, []))

        await self._client(handler).native_transfers_in_range(1, 1000, {BSC_OUR})

        assert sorted(asked) == [998, 999, 1000]

    async def test_foreign_recipient_is_ignored(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            body = __import__("json").loads(request.content)
            number = int(body["params"][0], 16)
            return httpx.Response(
                200,
                json=self._block(
                    number,
                    [
                        {
                            "hash": "0x" + "33" * 32,
                            "from": "0x" + "cc" * 20,
                            "to": "0x" + "dd" * 20,
                            "value": hex(10**17),
                        }
                    ],
                ),
            )

        events = await self._client(handler).native_transfers_in_range(
            10, 12, {BSC_OUR}
        )
        assert events == []

    async def test_empty_addresses_do_not_ask_the_node(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:  # pragma: no cover
            raise AssertionError("узел не должен опрашиваться")

        events = await self._client(handler).native_transfers_in_range(1, 2, set())
        assert events == []


class TestNativeGoesToUnmatched:
    """Сквозная проверка: перевод монеты попадает в очередь ручной привязки."""

    async def test_solana_coin_reaches_unmatched(self, session, merchant) -> None:
        """Сервис не молчит: перевод виден, и объяснено, что это монета сети."""
        from invora.db.models import UnmatchedTransfer, Wallet, WalletMode
        from invora.services.matching import MatchKind, record_native_transfer

        wallet = Wallet(
            merchant_id=merchant.id,
            network="solana",
            asset="USDC",
            address=SOL_OUR,
            address_norm=SOL_OUR,
            mode=WalletMode.AMOUNT,
        )
        session.add(wallet)
        await session.flush()

        event = native_transfers_from_transaction(
            sol_transaction(received=1_500_000_000), owner=SOL_OUR
        )[0]
        outcome = await record_native_transfer(
            session, wallet=wallet, event=event, now=datetime.now(timezone.utc)
        )

        assert outcome.kind is MatchKind.UNMATCHED
        assert "SOL" in outcome.reason
        stored = (
            await session.execute(
                UnmatchedTransfer.__table__.select().where(
                    UnmatchedTransfer.wallet_id == wallet.id
                )
            )
        ).all()
        assert len(stored) == 1

    async def test_repeat_is_a_duplicate(self, session, merchant) -> None:
        """Повторное чтение того же перевода не задваивает очередь."""
        from invora.db.models import Wallet, WalletMode
        from invora.services.matching import MatchKind, record_native_transfer

        wallet = Wallet(
            merchant_id=merchant.id,
            network="solana",
            asset="USDC",
            address=SOL_OUR,
            address_norm=SOL_OUR,
            mode=WalletMode.AMOUNT,
        )
        session.add(wallet)
        await session.flush()

        event = native_transfers_from_transaction(
            sol_transaction(received=1_500_000_000), owner=SOL_OUR
        )[0]
        await record_native_transfer(session, wallet=wallet, event=event)
        second = await record_native_transfer(session, wallet=wallet, event=event)

        assert second.kind is MatchKind.DUPLICATE


@pytest.mark.parametrize("network", ["tron", "bsc", "ton", "solana"])
def test_every_adapter_can_report_native_transfers(network: str) -> None:
    """У всех четырёх сетей умение есть — иначе где-то снова будет молчание."""
    from invora.chains.evm import EvmClient as Evm
    from invora.chains.solana import SolanaClient as Sol
    from invora.chains.ton import TonClient as Ton
    from invora.chains.tron import TronClient as Tron

    classes = {"tron": Tron, "bsc": Evm, "ton": Ton, "solana": Sol}
    assert hasattr(classes[network], "native_transfers_in_range")
