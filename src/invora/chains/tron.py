"""Адаптер Tron: нормализация адресов, разбор TRC20-логов, сканирование блоков.

Почему сканируем блоки, а не адреса: TronGrid на бесплатном тарифе считает
запросы, а опрос "по адресу" требует отдельного запроса на каждый адрес
(15 секунд × адрес ≈ 5760 запросов в сутки — потолок около 15 адресов).
`gettransactioninfobyblocknum` отдаёт все логи блока одним запросом.

Безопасность:
  * контракт сверяется с whitelist — на Tron массово рассылают фейковые "USDT";
  * берётся только лог события Transfer, а не поля транзакции;
  * результат исполнения проверяется по receipt.result == SUCCESS;
  * адрес получателя сравнивается в канонической форме (защита от address poisoning).
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
from dataclasses import dataclass

import httpx

from invora.chains.base import ChainError, RangeResult, TransferEvent, UnsupportedAddress

logger = logging.getLogger(__name__)

#: Предупреждаем о неразобранном адресе один раз на процесс: иначе смена
#: формата у провайдера утонула бы в спаме, а платежи бы не находились.
_address_format_warned = False


def _warn_address_format(raw: str) -> None:
    """Один раз сказать, что логи перестали разбираться.

    Молчаливое отбрасывание переводов — худший из возможных отказов: сервис
    работает, инвойсы создаются, а платежи «не приходят». Это стоит заметить
    в логах, а не выяснять от клиента.
    """
    global _address_format_warned
    if _address_format_warned:
        return
    _address_format_warned = True
    logger.warning(
        "адрес контракта в логе Tron не разобран (%r) — переводы будут теряться. "
        "Проверьте формат у провайдера: python scripts/verify_tron.py",
        raw[:80],
    )


def reset_address_format_warning() -> None:
    """Сбросить флаг предупреждения. Нужен тестам."""
    global _address_format_warned
    _address_format_warned = False

# keccak256("Transfer(address,address,uint256)")
TRC20_TRANSFER_TOPIC = "ddf252ad1be2c89b69c2b068fc378daa952ba7f163c4a11628f55a4df523b3ef"
TRON_ADDRESS_PREFIX = 0x41
TRON_ADDRESS_BYTES = 21
_B58_ALPHABET = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"
_B58_INDEX = {char: index for index, char in enumerate(_B58_ALPHABET)}


def b58encode(data: bytes) -> str:
    number = int.from_bytes(data, "big")
    encoded = ""
    while number > 0:
        number, remainder = divmod(number, 58)
        encoded = _B58_ALPHABET[remainder] + encoded
    padding = 0
    for byte in data:
        if byte == 0:
            padding += 1
        else:
            break
    return "1" * padding + encoded


def b58decode(value: str) -> bytes:
    number = 0
    for char in value:
        if char not in _B58_INDEX:
            raise UnsupportedAddress(f"недопустимый символ base58: {char!r}")
        number = number * 58 + _B58_INDEX[char]
    body = number.to_bytes((number.bit_length() + 7) // 8, "big")
    padding = 0
    for char in value:
        if char == "1":
            padding += 1
        else:
            break
    return b"\x00" * padding + body


def _checksum(payload: bytes) -> bytes:
    return hashlib.sha256(hashlib.sha256(payload).digest()).digest()[:4]


def b58check_encode(payload: bytes) -> str:
    return b58encode(payload + _checksum(payload))


def b58check_decode(value: str) -> bytes:
    raw = b58decode(value)
    if len(raw) < 5:
        raise UnsupportedAddress(f"слишком короткий base58check: {value!r}")
    payload, checksum = raw[:-4], raw[-4:]
    if _checksum(payload) != checksum:
        raise UnsupportedAddress(f"неверная контрольная сумма адреса: {value!r}")
    return payload


def normalize_address(address: str) -> str:
    """Привести адрес Tron к канонической форме (base58, `T...`).

    Принимает оба ходовых формата: base58 (`T...`) и hex (`41...`).
    Без этого половина платежей "не находится" — см. §3 архитектуры.
    """
    if not address or not isinstance(address, str):
        raise UnsupportedAddress("пустой адрес")
    candidate = address.strip()

    if candidate.startswith("T") and len(candidate) == 34:
        payload = b58check_decode(candidate)
        if len(payload) != TRON_ADDRESS_BYTES or payload[0] != TRON_ADDRESS_PREFIX:
            raise UnsupportedAddress(f"не похоже на адрес Tron: {address!r}")
        return b58check_encode(payload)

    hexed = candidate[2:] if candidate.lower().startswith("0x") else candidate

    if len(hexed) == 40:
        # Некоторые узлы (в том числе публичные) отдают адрес в логе как 20 байт
        # БЕЗ префикса 41 — в отличие от TronGrid REST. Без этой ветки не
        # разбирался ни один платёж: адрес контракта отвергался, и перевод
        # молча отбрасывался. Проверено на живом mainnet.
        try:
            body = bytes.fromhex(hexed)
        except ValueError as exc:
            raise UnsupportedAddress(f"не hex-адрес: {address!r}") from exc
        return b58check_encode(bytes([TRON_ADDRESS_PREFIX]) + body)

    if len(hexed) == 42:
        try:
            payload = bytes.fromhex(hexed)
        except ValueError as exc:
            raise UnsupportedAddress(f"не hex-адрес: {address!r}") from exc
        if payload[0] != TRON_ADDRESS_PREFIX:
            raise UnsupportedAddress(
                f"hex-адрес Tron должен начинаться с 41, получено {payload[0]:02x}"
            )
        return b58check_encode(payload)

    raise UnsupportedAddress(f"нераспознанный формат адреса Tron: {address!r}")


def address_from_topic(topic: str) -> str:
    """Достать адрес Tron из 32-байтового topic лога.

    В topic адрес лежит как 32 байта с выравниванием влево, значащие —
    последние 20, к которым нужно вернуть префикс 0x41.
    """
    raw = bytes.fromhex(topic[2:] if topic.startswith("0x") else topic)
    if len(raw) != 32:
        raise UnsupportedAddress(f"topic должен быть 32 байта, получено {len(raw)}")
    return b58check_encode(bytes([TRON_ADDRESS_PREFIX]) + raw[-20:])


@dataclass(frozen=True, slots=True)
class TronBlockScan:
    """Результат разбора одного блока."""

    block_number: int
    transfers: list[TransferEvent]


def decode_trc20_transfer(
    log: dict,
    *,
    block_number: int,
    tx_hash: str,
    log_index: int,
    block_hash: str | None = None,
) -> TransferEvent | None:
    """Разобрать один лог. Возвращает None, если это не Transfer.

    Не бросает исключение на мусорных логах: в блоке их большинство, и падать
    на первом же постороннем событии нельзя.
    """
    topics = log.get("topics") or []
    if len(topics) < 3:
        return None
    if topics[0].lower().removeprefix("0x") != TRC20_TRANSFER_TOPIC:
        return None
    data = log.get("data") or "0x"
    data = data[2:] if data.startswith("0x") else data
    if not data:
        return None
    try:
        amount_raw = int(data, 16)
        from_address = address_from_topic(topics[1])
        to_address = address_from_topic(topics[2])
    except (ValueError, UnsupportedAddress):
        return None
    if amount_raw <= 0:
        return None
    contract = log.get("address") or ""
    try:
        contract = normalize_address(contract)
    except UnsupportedAddress:
        # Не «мусорный лог», а сломанное ожидание формата: адрес контракта
        # есть, но мы его не понимаем. Это надо увидеть в логах.
        _warn_address_format(contract)
        return None
    return TransferEvent(
        network="tron",
        contract=contract,
        from_address=from_address,
        to_address=to_address,
        amount_raw=amount_raw,
        tx_hash=tx_hash,
        log_index=log_index,
        block_number=block_number,
        block_hash=block_hash,
    )


def parse_block_transaction_infos(
    infos: list[dict], *, block_number: int, block_hash: str | None = None
) -> list[TransferEvent]:
    """Разобрать ответ `gettransactioninfobyblocknum` в нормализованные переводы.

    Транзакции с неуспешным исполнением пропускаются: упавшая транзакция
    не должна закрывать инвойс.
    """
    events: list[TransferEvent] = []
    for info in infos or []:
        receipt = info.get("receipt") or {}
        result = receipt.get("result")
        if result is not None and str(result).upper() != "SUCCESS":
            continue
        tx_hash = info.get("id") or info.get("txID")
        if not tx_hash:
            continue
        logs = info.get("log") or []
        for log_index, log in enumerate(logs):
            event = decode_trc20_transfer(
                log,
                block_number=block_number,
                tx_hash=tx_hash,
                log_index=log_index,
                block_hash=block_hash,
            )
            if event is not None:
                events.append(event)
    return events


class TronClient:
    """Минимальный async-клиент Tron.

    Провайдеры перебираются по кругу: у российского хостинга зарубежный RPC —
    самая вероятная точка отказа (см. §8 архитектуры).
    """

    #: Логический идентификатор сети для привязки кошельков и курсора.
    #: Не путать с `tron_network` (mainnet/nile): в базе сеть всегда "tron".
    network = "tron"

    #: Сколько блоков читать одновременно. Восемь — компромисс: заметно быстрее
    #: последовательного чтения и не злит публичные узлы пачкой запросов.
    DEFAULT_CONCURRENCY = 8

    def __init__(
        self,
        rpc_urls: list[str],
        *,
        api_key: str = "",
        timeout: float = 15.0,
        transport: httpx.AsyncBaseTransport | None = None,
        concurrency: int = DEFAULT_CONCURRENCY,
    ) -> None:
        if not rpc_urls:
            raise ChainError("не задано ни одного Tron RPC")
        self._urls = list(rpc_urls)
        self._api_key = api_key
        self._timeout = timeout
        self._transport = transport
        self._concurrency = max(1, concurrency)
        self._preferred = 0

    def _headers(self) -> dict[str, str]:
        headers = {"Content-Type": "application/json"}
        if self._api_key:
            headers["TRON-PRO-API-KEY"] = self._api_key
        return headers

    async def _call(self, path: str, payload: dict) -> object:
        last_error: Exception | None = None
        for offset in range(len(self._urls)):
            index = (self._preferred + offset) % len(self._urls)
            url = self._urls[index].rstrip("/") + path
            try:
                async with httpx.AsyncClient(
                    timeout=self._timeout, transport=self._transport
                ) as client:
                    response = await client.post(url, json=payload, headers=self._headers())
                    response.raise_for_status()
                self._preferred = index
                return response.json()
            except (httpx.HTTPError, ValueError) as exc:
                last_error = exc
                continue
        raise ChainError(f"все Tron RPC недоступны: {last_error}") from last_error

    async def latest_block(self) -> int:
        data = await self._call("/wallet/getnowblock", {})
        if not isinstance(data, dict):
            raise ChainError("неожиданный ответ getnowblock")
        block_header = (data.get("block_header") or {}).get("raw_data") or {}
        number = block_header.get("number")
        if number is None:
            raise ChainError("в ответе getnowblock нет номера блока")
        return int(number)

    async def block_hash(self, block_number: int) -> str | None:
        data = await self._call("/wallet/getblockbynum", {"num": block_number})
        if not isinstance(data, dict):
            return None
        block_id = data.get("blockID")
        return str(block_id) if block_id else None

    async def transfers_in_block(self, block_number: int) -> list[TransferEvent]:
        data = await self._call("/wallet/gettransactioninfobyblocknum", {"num": block_number})
        if data is None:
            return []
        if not isinstance(data, list):
            raise ChainError("неожиданный ответ gettransactioninfobyblocknum")
        block_hash = None
        if data:
            block_hash = data[0].get("blockHash")
        return parse_block_transaction_infos(
            data, block_number=block_number, block_hash=block_hash
        )

    async def transfers_in_range(
        self,
        from_block: int,
        to_block: int,
        addresses: set[str] | frozenset[str],
    ) -> RangeResult:
        """Читает блоки пачками по несколько одновременно.

        Этапность здесь принципиальна: адаптер сообщает последний **непрерывно**
        прочитанный блок, иначе матчер сдвинул бы курсор за пределы прочитанного
        и платежи из пропущенного блока исчезли бы навсегда. Блок после ошибки
        не засчитывается, даже если успел прочитаться.

        Почему пачками, а не по одному. Tron делает блок каждые 3 секунды,
        а один запрос `gettransactioninfobyblocknum` из медленной сети идёт
        секунды. Последовательное чтение вполне может оказаться медленнее
        самой цепи: тогда курсор отстаёт всё сильнее и не догоняет никогда,
        а платежи не находятся. Проверено на живой сети: перевод пролежал
        ненайденным 9 минут.

        Честно о том, что даёт параллельность. Замеры разошлись: в одном
        прогоне восемь одновременных запросов дали 1.04 блока в секунду против
        0.19 при последовательном чтении, в другом — 0.21 против 0.19, то есть
        почти ничего. Причина понятна: узел сам ограничивает частоту, и когда
        он это делает, параллельность бесполезна. Вывод из этого не «пачками
        быстрее», а более неприятный: **чтение по блоку на запрос плохо
        масштабируется по определению**, потому что запросов столько же,
        сколько блоков. При небольшой задержке это терпимо, при большой —
        не работает вовсе. Правильное решение — спрашивать переводы по адресам
        (TronGrid v1 `/v1/accounts/{address}/transactions/trc20`: один запрос
        на мерчанта вместо запроса на блок). Оно запланировано, а пачки
        оставлены как улучшение, не как решение.

        Контракты не фильтруются: проверка «тот ли это токен» остаётся
        в матчере, где есть доступ к реестру активов.
        """
        if not addresses:
            return RangeResult(last_block=from_block - 1, complete=True)
        if to_block < from_block:
            return RangeResult(last_block=from_block - 1, complete=True)

        events: list[TransferEvent] = []
        last_block = from_block - 1
        semaphore = asyncio.Semaphore(self._concurrency)

        async def fetch(number: int) -> list[TransferEvent]:
            async with semaphore:
                return await self.transfers_in_block(number)

        for start in range(from_block, to_block + 1, self._concurrency):
            numbers = list(
                range(start, min(start + self._concurrency, to_block + 1))
            )
            results = await asyncio.gather(
                *(fetch(number) for number in numbers), return_exceptions=True
            )
            for number, outcome in zip(numbers, results, strict=True):
                if isinstance(outcome, BaseException):
                    reason = (
                        str(outcome)
                        if isinstance(outcome, ChainError)
                        else f"{type(outcome).__name__}: {outcome}"
                    )
                    logger.warning(
                        "блок %s не прочитан (%s): дальше читать нельзя, "
                        "иначе платежи из пропущенных блоков потеряются",
                        number,
                        reason,
                    )
                    return RangeResult(
                        events=events,
                        last_block=last_block,
                        complete=False,
                        error=reason,
                    )
                last_block = number
                events.extend(
                    event for event in outcome if event.to_address in addresses
                )
        return RangeResult(events=events, last_block=last_block, complete=True)
