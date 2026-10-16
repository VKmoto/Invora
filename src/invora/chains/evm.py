"""Адаптер EVM-сетей (BSC первой).

Отличия от Tron, которые важны для корректности:
  * адреса — hex в нижнем регистре, а не base58. Приведение к канону
    обязательно, иначе один и тот же адрес в разных регистрах не совпадёт;
  * у BSC-USD **18** знаков после запятой, а не 6. Значения здесь всегда
    в младших единицах токена, поэтому путаница дала бы ошибку в 10^12 раз;
  * чтение идёт не по блокам, а через `eth_getLogs` с фильтром по получателю:
    один запрос покрывает диапазон и пачку адресов сразу.

Проверка «тот ли это токен» остаётся в матчере — здесь только сеть.
Но список контрактов обязателен: `eth_getLogs` без фильтра по адресу
вернул бы все события сети.
"""

from __future__ import annotations

import logging
from collections.abc import Sequence

import httpx

from invora.i18n import t
from invora.chains.base import (
    NATIVE_CONTRACT,
    NATIVE_LOG_INDEX,
    AddressBalance,
    Balance,
    ChainError,
    RangeResult,
    TransferEvent,
    UnsupportedAddress,
)
from invora.core.assets import NATIVE_DECIMALS, NATIVE_SYMBOLS

#: Селектор вызова `balanceOf(address)`.
TOKEN_BALANCE_SELECTOR = "0x70a08231"

logger = logging.getLogger(__name__)


def _hex_to_int(value: object, *, what: str) -> int:
    """Перевести hex-ответ узла в число.

    `"0x"` и `"0x0"` — это честный ноль: так отвечает узел про адрес,
    на котором ничего нет. А вот ОТСУТСТВИЕ ответа нулём считать нельзя:
    пустой счёт и сломанный провайдер выглядели бы одинаково, и владелец
    увидел бы «0 BNB» вместо «прочитать не удалось».
    """
    if value is None:
        raise ChainError(f"{what}: узел не вернул значение")
    if not isinstance(value, str) or not value.startswith("0x"):
        raise ChainError(f"{what}: неожиданный ответ {value!r}")
    try:
        return int(value, 16)
    except ValueError as exc:
        raise ChainError(f"{what}: не разобран {value!r}") from exc

# keccak256("Transfer(address,address,uint256)") — тот же, что у TRC20.
TRANSFER_TOPIC = "0xddf252ad1be2c89b69c2b068fc378daa952ba7f163c4a11628f55a4df523b3ef"
ADDRESS_HEX_LENGTH = 40
TOPIC_HEX_LENGTH = 64

#: Потолки на один запрос. Публичные RPC отклоняют слишком широкие диапазоны
#: и слишком длинные списки адресов, поэтому дробим сами.
DEFAULT_MAX_BLOCKS_PER_REQUEST = 2_000
DEFAULT_MAX_ADDRESSES_PER_REQUEST = 100

#: Сколько последних блоков просматривать в поисках перевода монеты сети.
#:
#: Число маленькое и это осознанный размен. Перевод монеты сети нельзя найти
#: через журналы событий: журналов у него нет вовсе, поэтому приходится читать
#: блоки целиком, по запросу на блок. У BSC блок выходит раз в три секунды,
#: а матчер просыпается раз в пятнадцать — значит пяти блоков хватает, чтобы
#: не отставать в обычной работе.
#:
#: Обратная сторона: если матчер отстал и нагоняет сотни блоков, проверяется
#: только хвост диапазона. Перевод монеты сети, попавший в пропущенную
#: середину, замечен не будет. Это по-прежнему лучше, чем не замечать
#: их никогда, но знать об этом надо: ошибка плательщика — редкий случай,
#: а лишние запросы к публичному узлу — постоянные.
DEFAULT_NATIVE_SCAN_BLOCKS = 5


def _strip_hex(value: str) -> str:
    return value[2:] if value.lower().startswith("0x") else value


def normalize_address(address: str) -> str:
    """Привести адрес EVM к канонической форме: `0x` + нижний регистр.

    Контрольная сумма EIP-55 намеренно не проверяется: несовпадение регистра
    в ней означало бы отказ в приёме корректного адреса, а сопоставление
    платежей всё равно идёт без учёта регистра.
    """
    if not address or not isinstance(address, str):
        raise UnsupportedAddress(t("err.address.empty"))
    candidate = _strip_hex(address.strip())
    if len(candidate) != ADDRESS_HEX_LENGTH:
        raise UnsupportedAddress(
                    t(
                        "err.address.evm_length",
                        expected=ADDRESS_HEX_LENGTH,
                        length=len(candidate),
                    )
                )
    try:
        int(candidate, 16)
    except ValueError as exc:
        raise UnsupportedAddress(t("err.address.not_hex", address=repr(address))) from exc
    return "0x" + candidate.lower()


def pad_topic(address: str) -> str:
    """Адрес как 32-байтовый topic: 12 нулевых байт и 20 байт адреса."""
    return "0x" + "0" * (TOPIC_HEX_LENGTH - ADDRESS_HEX_LENGTH) + normalize_address(address)[2:]


def address_from_topic(topic: str) -> str:
    raw = _strip_hex(topic)
    if len(raw) != TOPIC_HEX_LENGTH:
        raise UnsupportedAddress(
                    t("err.topic.length", length=len(raw) // 2)
                )
    try:
        bytes.fromhex(raw)
    except ValueError as exc:
        raise UnsupportedAddress(t("err.topic.not_hex", topic=repr(topic))) from exc
    return "0x" + raw[-ADDRESS_HEX_LENGTH:].lower()


def decode_transfer_log(log: dict, *, network: str) -> TransferEvent | None:
    """Разобрать один лог. Возвращает None, если это не Transfer.

    Мусорные логи не должны ронять обработку: в диапазоне их большинство,
    если фильтр по теме не сработал.
    """
    if log.get("removed"):
        # Лог отменён реоргом — принимать его нельзя даже на этапе обнаружения.
        return None
    topics = log.get("topics") or []
    if len(topics) < 3:
        return None
    if _strip_hex(str(topics[0])).lower() != TRANSFER_TOPIC[2:]:
        return None

    data = _strip_hex(str(log.get("data") or ""))
    if not data:
        return None

    try:
        amount_raw = int(data, 16)
        from_address = address_from_topic(str(topics[1]))
        to_address = address_from_topic(str(topics[2]))
        contract = normalize_address(str(log.get("address") or ""))
        block_number = int(str(log.get("blockNumber") or "0x0"), 16)
        log_index = int(str(log.get("logIndex") or "0x0"), 16)
    except (ValueError, UnsupportedAddress):
        return None

    if amount_raw <= 0:
        return None

    tx_hash = str(log.get("transactionHash") or "").lower()
    if not tx_hash:
        return None

    block_hash = log.get("blockHash")
    return TransferEvent(
        network=network,
        contract=contract,
        from_address=from_address,
        to_address=to_address,
        amount_raw=amount_raw,
        tx_hash=tx_hash,
        log_index=log_index,
        block_number=block_number,
        block_hash=str(block_hash).lower() if block_hash else None,
    )


class EvmClient:
    """Минимальный JSON-RPC клиент EVM с перебором провайдеров."""

    def __init__(
        self,
        rpc_urls: list[str],
        *,
        network: str,
        contracts: set[str] | frozenset[str],
        timeout: float = 15.0,
        transport: httpx.AsyncBaseTransport | None = None,
        max_blocks_per_request: int = DEFAULT_MAX_BLOCKS_PER_REQUEST,
        max_addresses_per_request: int = DEFAULT_MAX_ADDRESSES_PER_REQUEST,
        native_scan_blocks: int = DEFAULT_NATIVE_SCAN_BLOCKS,
    ) -> None:
        if not rpc_urls:
            raise ChainError("не задано ни одного EVM RPC")
        if not contracts:
            # Без фильтра по адресу eth_getLogs вернёт все события сети.
            raise ChainError("не задан ни один контракт: eth_getLogs вернул бы всю сеть")
        self.network = network
        self._urls = list(rpc_urls)
        self._contracts = {normalize_address(item) for item in contracts}
        self._timeout = timeout
        self._transport = transport
        self._max_blocks = max(1, max_blocks_per_request)
        self._max_addresses = max(1, max_addresses_per_request)
        self._native_scan_blocks = max(0, native_scan_blocks)
        self._preferred = 0

    async def _call(self, method: str, params: list) -> object:
        payload = {"jsonrpc": "2.0", "id": 1, "method": method, "params": params}
        last_error: Exception | None = None
        for offset in range(len(self._urls)):
            index = (self._preferred + offset) % len(self._urls)
            url = self._urls[index]
            try:
                async with httpx.AsyncClient(
                    timeout=self._timeout, transport=self._transport
                ) as client:
                    response = await client.post(url, json=payload)
                    response.raise_for_status()
                body = response.json()
            except (httpx.HTTPError, ValueError) as exc:
                last_error = exc
                continue

            if not isinstance(body, dict):
                last_error = ChainError("ответ не является JSON-объектом")
                continue
            if body.get("error"):
                last_error = ChainError(f"RPC вернул ошибку: {body['error']}")
                continue
            self._preferred = index
            return body.get("result")

        raise ChainError(f"все EVM RPC недоступны: {last_error}") from last_error

    async def latest_block(self) -> int:
        result = await self._call("eth_blockNumber", [])
        if not isinstance(result, str):
            raise ChainError("неожиданный ответ eth_blockNumber")
        return int(result, 16)

    async def block_hash(self, block_number: int) -> str | None:
        result = await self._call("eth_getBlockByNumber", [hex(block_number), False])
        if not isinstance(result, dict):
            return None
        block_hash = result.get("hash")
        return str(block_hash).lower() if block_hash else None

    async def balances(
        self,
        addresses: set[str] | frozenset[str],
        tokens: Sequence[tuple[str, str, int]] = (),
    ) -> list[AddressBalance]:
        """Балансы адресов: монета сети и указанные токены.

        Монета сети показывается всегда, даже когда на счету ноль: без BNB
        адрес не оплатит комиссию, и «0 BNB» — это предупреждение, а не
        пустая строка. Токен тоже показывается всегда: это актив, который
        мы принимаем в оплату, и ноль на нём — нужная строка.
        """
        result: list[AddressBalance] = []
        for raw in sorted(addresses):
            try:
                address = normalize_address(str(raw))
            except UnsupportedAddress as exc:
                result.append(
                    AddressBalance(network=self.network, address=str(raw), error=str(exc))
                )
                continue

            balances: list[Balance] = []
            errors: list[str] = []
            try:
                amount = await self._native_balance(address)
                balances.append(
                    Balance(
                        contract="",
                        amount_raw=amount,
                        decimals=NATIVE_DECIMALS.get(self.network, 18),
                        symbol=NATIVE_SYMBOLS.get(self.network, "?"),
                    )
                )
            except ChainError as exc:
                errors.append(f"монета сети: {exc}")

            for contract, symbol, decimals in tokens:
                try:
                    amount = await self._token_balance(address, contract)
                except ChainError as exc:
                    errors.append(f"{symbol}: {exc}")
                    continue
                # ТОКЕН ПОКАЗЫВАЕТСЯ ВСЕГДА, даже когда на счету ноль.
                # Это актив, который мы принимаем в оплату, и строка
                # «0.000000 USDT» — нужная: её отсутствие читается как «этот
                # адрес вообще не для USDT», а монета сети, наоборот, видна
                # отдельной строкой и в оплату не идёт.
                balances.append(
                    Balance(
                        contract=contract,
                        amount_raw=amount,
                        decimals=decimals,
                        symbol=symbol,
                    )
                )

            result.append(
                AddressBalance(
                    network=self.network,
                    address=address,
                    balances=balances,
                    error="; ".join(errors) if errors else None,
                )
            )
        return result

    async def _native_balance(self, address: str) -> int:
        """Баланс монеты сети в wei."""
        result = await self._call("eth_getBalance", [address, "latest"])
        return _hex_to_int(result, what="баланс монеты сети")

    async def _token_balance(self, address: str, contract: str) -> int:
        """Баланс токена: вызов balanceOf через eth_call.

        Селектор `0x70a08231` — это `balanceOf(address)`, аргумент дополняется
        нулями до 32 байт. Значение читается из ответа целиком: контракты
        возвращают ровно 32 байта, и обрезать его нельзя — у 18-значных активов
        сумма не влезает в младшие 8 байт.
        """
        body = normalize_address(address)
        data = TOKEN_BALANCE_SELECTOR + body[2:].rjust(64, "0")
        result = await self._call(
            "eth_call", [{"to": normalize_address(contract), "data": data}, "latest"]
        )
        return _hex_to_int(result, what="баланс токена")

    async def _get_logs(
        self, from_block: int, to_block: int, addresses: list[str]
    ) -> list[dict]:
        params = [
            {
                "fromBlock": hex(from_block),
                "toBlock": hex(to_block),
                "address": sorted(self._contracts),
                "topics": [TRANSFER_TOPIC, None, [pad_topic(item) for item in addresses]],
            }
        ]
        result = await self._call("eth_getLogs", params)
        if result is None:
            return []
        if not isinstance(result, list):
            raise ChainError("неожиданный ответ eth_getLogs")
        return [item for item in result if isinstance(item, dict)]

    async def native_transfers_in_range(
        self,
        from_block: int,
        to_block: int,
        addresses: set[str] | frozenset[str],
    ) -> list[TransferEvent]:
        """Поступления монеты сети (BNB, ETH) на указанные адреса.

        Нужны не для зачисления — принимать плату монетой сети мы не умеем, —
        а чтобы не молчать: плательщик может отправить BNB вместо USDT, и тогда
        деньги ушли на адрес приёма, а сервис не сказал об этом ни строчки.

        Способ чтения здесь единственный возможный: у перевода монеты нет
        журналов событий, поэтому блоки читаются целиком, вместе с транзакциями.
        Это на порядок дороже чтения журналов, поэтому просматривается только
        хвост диапазона — сколько именно, сказано в `native_scan_blocks`.

        **Ошибка чтения здесь не прерывает проход.** Это не мягкость, а
        необходимость: поиск монет идёт в том же проходе, что и платежи, и если
        дать ему упасть, курсор не сдвинется — матчер начнёт перечитывать те же
        блоки и перестанет находить ЛЮБЫЕ платежи. Ошибка одной сети не должна
        стоить нам приёма токенов, поэтому она логируется и останавливает
        только сам поиск монет.
        """
        if not addresses or to_block < from_block:
            return []
        if self._native_scan_blocks == 0:
            return []

        targets = {normalize_address(item) for item in addresses}
        start = max(from_block, to_block - self._native_scan_blocks + 1)
        events: list[TransferEvent] = []

        for number in range(start, to_block + 1):
            try:
                block = await self._call("eth_getBlockByNumber", [hex(number), True])
            except ChainError as exc:
                logger.warning(
                    "поиск переводов монеты сети остановлен на блоке %s: %s. "
                    "Платежи токенами это не затрагивает",
                    number,
                    exc,
                )
                break
            if not isinstance(block, dict):
                continue
            block_hash = block.get("hash")
            for tx in block.get("transactions") or []:
                if not isinstance(tx, dict):
                    continue
                recipient_raw = tx.get("to")
                if not recipient_raw:
                    continue  # создание контракта: получателя нет
                try:
                    recipient = normalize_address(str(recipient_raw))
                except UnsupportedAddress:
                    continue
                if recipient not in targets:
                    continue
                try:
                    value = _hex_to_int(tx.get("value"), what="value транзакции")
                except ChainError:
                    continue
                if value <= 0:
                    continue
                try:
                    sender = normalize_address(str(tx.get("from") or ""))
                except UnsupportedAddress:
                    sender = ""
                events.append(
                    TransferEvent(
                        network=self.network,
                        contract=NATIVE_CONTRACT,
                        from_address=sender,
                        to_address=recipient,
                        amount_raw=value,
                        tx_hash=str(tx.get("hash") or ""),
                        # Минус единица не совпадёт с настоящим индексом лога:
                        # они начинаются с нуля (см. `NATIVE_LOG_INDEX`).
                        log_index=NATIVE_LOG_INDEX,
                        block_number=number,
                        block_hash=str(block_hash) if block_hash else None,
                    )
                )
        return events

    async def transfers_in_range(
        self,
        from_block: int,
        to_block: int,
        addresses: set[str] | frozenset[str],
    ) -> RangeResult:
        """Переводы диапазона: `eth_getLogs` вместо перебора блоков.

        Диапазон и список адресов дробятся: публичные RPC отклоняют слишком
        широкие запросы. Диапазон считается прочитанным только после успеха
        всех пачек адресов — иначе `last_block` завысил бы прогресс.
        """
        if not addresses or to_block < from_block:
            return RangeResult(last_block=from_block - 1, complete=True)

        normalized = sorted({normalize_address(item) for item in addresses})
        events: list[TransferEvent] = []
        seen: set[tuple[str, int]] = set()
        last_complete = from_block - 1

        for chunk_start in range(from_block, to_block + 1, self._max_blocks):
            chunk_end = min(chunk_start + self._max_blocks - 1, to_block)
            for batch_start in range(0, len(normalized), self._max_addresses):
                batch = normalized[batch_start : batch_start + self._max_addresses]
                try:
                    logs = await self._get_logs(chunk_start, chunk_end, batch)
                except ChainError as exc:
                    return RangeResult(
                        events=events,
                        last_block=last_complete,
                        complete=False,
                        error=str(exc),
                    )
                for log in logs:
                    event = decode_transfer_log(log, network=self.network)
                    if event is None:
                        continue
                    if event.dedup_key in seen:
                        continue
                    seen.add(event.dedup_key)
                    events.append(event)
            last_complete = chunk_end

        return RangeResult(events=events, last_block=last_complete, complete=True)
