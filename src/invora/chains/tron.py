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
from collections.abc import Sequence
from dataclasses import dataclass, replace
from urllib.parse import urlsplit

import httpx

from invora.i18n import t
from invora.chains.base import (
    NATIVE_CONTRACT,
    AddressBalance,
    Balance,
    ChainError,
    RangeResult,
    TransferEvent,
    UnsupportedAddress,
)
from invora.core.assets import NATIVE_DECIMALS, NATIVE_SYMBOLS

logger = logging.getLogger(__name__)

#: Сколько страниц ответа v1 разрешено прочитать для одного адреса за проход.
#:
#: v1 отдаёт не больше 200 записей за раз и продолжение в `meta.fingerprint`.
#: Раньше продолжение не запрашивалось вовсе: если на кошелёк за окно пришло
#: больше 200 переводов, лишние МОЛЧА исчезали — перевод есть в цепи, а для
#: сервиса его нет. Проверено на живом узле: `fingerprint` это настоящий
#: курсор, страницы не пересекаются.
#:
#: 10 страниц — это 2000 переводов на адрес за один проход. Потолок нужен,
#: чтобы сбойный ответ не превратился в бесконечный цикл, и о его достижении
#: сообщается в лог: тихий предел был бы той же потерей, только незаметной.
DEFAULT_MAX_V1_PAGES = 10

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
            raise UnsupportedAddress(t("err.address.tron_char", char=repr(char)))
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
        raise UnsupportedAddress(t("err.address.tron_short", value=repr(value)))
    payload, checksum = raw[:-4], raw[-4:]
    if _checksum(payload) != checksum:
        raise UnsupportedAddress(t("err.address.tron_checksum", value=repr(value)))
    return payload


def normalize_address(address: str) -> str:
    """Привести адрес Tron к канонической форме (base58, `T...`).

    Принимает оба ходовых формата: base58 (`T...`) и hex (`41...`).
    Без этого половина платежей "не находится" — см. §3 архитектуры.
    """
    if not address or not isinstance(address, str):
        raise UnsupportedAddress(t("err.address.empty"))
    candidate = address.strip()

    if candidate.startswith("T") and len(candidate) == 34:
        payload = b58check_decode(candidate)
        if len(payload) != TRON_ADDRESS_BYTES or payload[0] != TRON_ADDRESS_PREFIX:
            raise UnsupportedAddress(t("err.address.tron_format", address=repr(address)))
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
            raise UnsupportedAddress(t("err.address.not_hex", address=repr(address))) from exc
        return b58check_encode(bytes([TRON_ADDRESS_PREFIX]) + body)

    if len(hexed) == 42:
        try:
            payload = bytes.fromhex(hexed)
        except ValueError as exc:
            raise UnsupportedAddress(t("err.address.not_hex", address=repr(address))) from exc
        if payload[0] != TRON_ADDRESS_PREFIX:
            raise UnsupportedAddress(
                            t("err.address.tron_prefix", prefix=f"{payload[0]:02x}")
                        )
        return b58check_encode(payload)

    raise UnsupportedAddress(
                t("err.address.tron_unknown", address=repr(address))
            )


def address_from_topic(topic: str) -> str:
    """Достать адрес Tron из 32-байтового topic лога.

    В topic адрес лежит как 32 байта с выравниванием влево, значащие —
    последние 20, к которым нужно вернуть префикс 0x41.
    """
    raw = bytes.fromhex(topic[2:] if topic.startswith("0x") else topic)
    if len(raw) != 32:
        raise UnsupportedAddress(t("err.topic.length", length=len(raw)))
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


class TronV1Unsupported(ChainError):
    """Узел не поддерживает TronGrid v1 (`/v1/...`).

    Отделено от прочих ошибок намеренно: это единственная причина, по которой
    стоит навсегда отказаться от чтения по адресам. Временный сбой сети или
    узла — не причина: иначе один неудачный запрос переводил бы адаптер на
    медленный режим до перезапуска.
    """


class RateLimited(ChainError):
    """Узел просит подождать: это лимит запросов, а не поломка узла.

    Отдельный тип нужен потому, что по этой разнице принимается решение:
    при лимите проход пропускается (курсор не двигается, платежи не теряются),
    а при иной поломке пробуется чтение блоками. Пока решение принималось
    по тексту ошибки, оно однажды сломалось: сообщение о лимите формируем
    мы сами, и в нём не оказалось ни «429», ни «Too Many Requests» — лимит
    остался нераспознанным, и один ответ узла превратился в штурм блоками.
    Тип исключения от формулировки не зависит.
    """


class TronClient:
    """Минимальный async-клиент Tron.

    Провайдеры перебираются по кругу: у российского хостинга зарубежный RPC —
    самая вероятная точка отказа (см. §8 архитектуры).
    """

    #: Логический идентификатор сети для привязки кошельков и курсора.
    #: Не путать с `tron_network` (mainnet/nile): в базе сеть всегда "tron".
    network = "tron"

    #: Сколько блоков читать одновременно в запасном режиме. Восемь —
    #: компромисс: заметно быстрее последовательного чтения и не злит публичные
    #: узлы пачкой запросов. Помогает не всегда: узел сам ограничивает частоту.
    DEFAULT_CONCURRENCY = 8
    #: Режимы чтения переводов: по адресам (дешевле) и по блокам (запасной).
    SCAN_ADDRESS = "address"
    SCAN_BLOCK = "block"
    #: Потолок кэшей блоков и транзакций. Блоки и транзакции неизменяемы,
    #: поэтому кэш безопасен; потолок нужен, чтобы он не рос бесконечно.
    DEFAULT_CACHE_LIMIT = 5_000
    #: На сколько блоков назад расширяется окно запроса в режиме адресов.
    #:
    #: Это защита от отставания ИНДЕКСАТОРА, и без неё режим был бы ненадёжен.
    #: Узел отдаёт блок сразу, а индекс переводов по адресам наполняется
    #: с задержкой. Если сдвинуть курсор на `to_block`, а перевод появится
    #: в индексе позже (и его блок ≤ to_block), мы его больше не спросим —
    #: платёж потеряется навсегда. Поэтому каждый проход перечитывает ещё
    #: и окно позади курсора. Повторы безопасны: идемпотентность держится
    #: на паре (хеш транзакции, индекс лога), а она в обоих режимах одинакова.
    DEFAULT_ADDRESS_OVERLAP = 200

    def __init__(
        self,
        rpc_urls: list[str],
        *,
        api_key: str = "",
        timeout: float = 15.0,
        transport: httpx.AsyncBaseTransport | None = None,
        concurrency: int = DEFAULT_CONCURRENCY,
        scan_mode: str = SCAN_ADDRESS,
        block_rpc_urls: list[str] | None = None,
        v1_page_size: int = 200,
        max_v1_pages: int = DEFAULT_MAX_V1_PAGES,
        cache_limit: int = DEFAULT_CACHE_LIMIT,
        address_overlap_blocks: int = DEFAULT_ADDRESS_OVERLAP,
    ) -> None:
        if not rpc_urls:
            raise ChainError("не задано ни одного Tron RPC")
        self._urls = list(rpc_urls)
        self._api_key = api_key
        self._timeout = timeout
        self._transport = transport
        self._concurrency = max(1, concurrency)
        self._block_rpc_urls = [url for url in (block_rpc_urls or []) if url.strip()]
        #: Кому можно показывать ключ TronGrid. Ключ выдан для адресного чтения
        #: (`/v1/...`), поэтому его получают узлы с «trongrid» в имени — то есть
        #: те, для кого он и предназначен. Чужие блочные узлы ключа не получают:
        #: иначе он уезжал бы третьим лицам, а ключ открывает платную квоту
        #: владельца. См. `_headers`.
        self._key_hosts = {
            urlsplit(url).netloc
            for url in self._urls + self._block_rpc_urls
            if "trongrid" in urlsplit(url).netloc
        }
        self._scan_mode = (
            scan_mode if scan_mode in (self.SCAN_ADDRESS, self.SCAN_BLOCK)
            else self.SCAN_ADDRESS
        )
        self._v1_page_size = max(1, min(v1_page_size, 200))
        self._max_v1_pages = max(1, max_v1_pages)
        self._blocks_cache_limit = max(1, cache_limit)
        self._transactions_cache_limit = max(1, cache_limit)
        self._address_overlap = max(0, address_overlap_blocks)
        self._blocks: dict[int, tuple[int, str | None]] = {}
        self._transactions: dict[str, dict | None] = {}
        self._preferred = 0

    @property
    def scan_mode(self) -> str:
        """Действующий режим чтения. Может смениться сам при недоступности v1."""
        return self._scan_mode

    def _headers(self, url: str) -> dict[str, str]:
        """Заголовки запроса к конкретному узлу.

        КЛЮЧ TronGrid УХОДИТ ТОЛЬКО НА УЗЛЫ TronGrid. Заголовок ходил на любой
        узел из списка, и пока в списке был один TronGrid, это было незаметно.
        Как только в блочный список добавляются чужие узлы (а добавлять их надо:
        у бесплатных к вечеру выбирается квота), ключ начал бы уезжать третьим
        лицам: он даёт доступ к платной квоте владельца.
        """
        headers = {"Content-Type": "application/json"}
        if self._api_key and (urlsplit(url).netloc in self._key_hosts):
            headers["TRON-PRO-API-KEY"] = self._api_key
        return headers

    def _urls_for(self, path: str) -> list[str]:
        """Какими узлами читать этот путь.

        Тяжёлый путь — чтение блока вместе с его переводами (запрос на блок).
        Для него можно задать отдельный список узлов: те, что не считают
        суточную квоту. Если список пуст, читаем общим — прежнее поведение.
        """
        # Всё, кроме адресных методов TronGrid (`/v1/…`), — это обычные методы
        # узла: вершина цепи, блок по номеру, переводы блока. Их умеет любой
        # узел, и именно они составляют основную часть запросов при чтении
        # по блокам. Поэтому в блочный список уходит ВСЁ, кроме `/v1/…`:
        # иначе блочный режим продолжал бы выбивать квоту адресного узла
        # методом `getblockbynum` — это и было видно в живом логе (десятки
        # ответов 429 на `getblockbynum` при работающем втором узле).
        if self._block_rpc_urls and not path.startswith("/v1/"):
            return self._block_rpc_urls
        return self._urls

    async def _call(self, path: str, payload: dict) -> object:
        # Лимит узла — это НЕ «узел сломан», а «подожди». Разница дорогая:
        # раньше первый же ответ 429 валил весь проход, а следующий проход
        # переключался на чтение блоками, которое делает запрос на каждый
        # блок — то есть один лимит превращался в десятки запросов и лимит
        # продлевался сам собой. Проверено на живом запуске: восемь ответов
        # 429 за одну секунду, и всё из-за одного упёршегося запроса.
        #
        # Поэтому здесь пауза с повтором, и она растёт: 1 с, затем 2 с.
        # Числа маленькие намеренно — ждать дольше дороже, чем проиграть
        # один проход, а проход безопасен: курсор не сдвигается, платежи
        # из непрочитанных блоков не теряются.
        attempts = 3
        pause_seconds = 1.0
        last_error: Exception | None = None
        # Помним, что ХОТЬ ОДИН узел ответил «слишком много запросов».
        # Это важно не для галочки: перебор провайдеров перезаписывает
        # последнюю ошибку, и ответ соседнего узла («не поддерживаю такой
        # путь», 404) затирал настоящую причину. Из-за этого правило «при
        # лимите блоками не читаем» не срабатывало, и один лимит
        # превращался в штурм узла чтением блоков. Проверено на живом
        # запуске: TronGrid — 429, publicnode — 404, вывод «v1 недоступен»,
        # дальше сотни запросов блоков.
        limited_seen = False

        urls = self._urls_for(path)
        for offset in range(len(urls)):
            index = (self._preferred + offset) % len(urls)
            url = urls[index].rstrip("/") + path
            for attempt in range(attempts):
                try:
                    async with httpx.AsyncClient(
                        timeout=self._timeout, transport=self._transport
                    ) as client:
                        response = await client.post(
                            url, json=payload, headers=self._headers(url)
                        )
                        response.raise_for_status()
                    self._preferred = index
                    return response.json()
                except httpx.HTTPStatusError as exc:
                    last_error = exc
                    limited = exc.response.status_code == 429
                    if limited:
                        limited_seen = True
                    if not limited or attempt + 1 >= attempts:
                        # Не лимит — идём к следующему узлу. Лимит и попытки
                        # кончились — тоже: пусть решает вызывающий.
                        break
                    await asyncio.sleep(pause_seconds * (attempt + 1))
                except (httpx.HTTPError, ValueError) as exc:
                    last_error = exc
                    break
        # Настоящую причину не скрываем: если узел просил подождать, так
        # и пишем, даже когда последним ответил другой узел. От этого текста
        # зависит решение вызывающего: при лимите проход пропускается,
        # а при иной поломке пробуется чтение блоками.
        if limited_seen:
            # Достаточно того, что ХОТЬ ОДИН узел ответил лимитом: причину
            # не скрываем ответом соседнего узла и называем её типом, а не
            # словами. Так решение о пропуске прохода не зависит от того,
            # кто ответил последним и какими словами.
            raise RateLimited(
                "все Tron RPC недоступны: узел просит подождать (лимит "
                f"запросов). Последняя ошибка: {last_error}"
            ) from last_error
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
        events = parse_block_transaction_infos(data, block_number=block_number)
        if not events:
            return events

        # Хеш блока нужен конфирмеру, чтобы замечать реорги, а в ответе
        # gettransactioninfobyblocknum его НЕТ — раньше здесь бралось поле
        # blockHash, которого в ответе не бывает, и хеш всегда оставался пустым.
        # То есть поиск реоргов в этом режиме не работал вовсе. Спрашиваем
        # отдельно, но только если в блоке действительно был перевод: платить
        # запросом за каждый блок, где ничего не произошло, незачем.
        block_hash = (await self._block_info(block_number))[1]
        if block_hash is None:
            return events
        return [replace(event, block_hash=block_hash) for event in events]

    async def transfers_in_range(
        self,
        from_block: int,
        to_block: int,
        addresses: set[str] | frozenset[str],
    ) -> RangeResult:
        """Переводы на указанные адреса за диапазон блоков.

        Два режима чтения, и по умолчанию используется тот, что дешевле.

        **По адресам** (`address`, по умолчанию). Спрашиваем у TronGrid v1
        переводы каждого адреса за интервал времени: один запрос на мерчанта
        вместо запроса на каждый блок. Это принципиально, потому что при
        чтении по блокам запросов столько же, сколько блоков: при малой
        задержке терпимо, при большой — не работает вовсе (проверено на живой
        сети: платёж пролежал ненайденным 9 минут). Режим требует TronGrid:
        `/v1/...` есть не у всякого узла.

        **По блокам** (`block`). Исходный режим: читаем блоки пачками.
        Остаётся запасным — если узел не поддерживает v1, адаптер сам
        переключается на него и больше не пробует.

        Что бы ни было источником **списка** транзакций, сами данные о переводе
        берутся из логов транзакции (`gettransactioninfobyid`) и разбираются
        нашим же кодом. Так разбор остаётся одним и тем же в обоих режимах,
        и индекс не решает за нас ни сумму, ни получателя.
        """
        if not addresses:
            return RangeResult(last_block=from_block - 1, complete=True)
        if to_block < from_block:
            return RangeResult(last_block=from_block - 1, complete=True)

        if self._scan_mode == self.SCAN_ADDRESS:
            try:
                return await self._transfers_by_address(from_block, to_block, addresses)
            except TronV1Unsupported as exc:
                # Узел без v1 — не повод не работать. Переключаемся один раз
                # и навсегда, чтобы не платить за попытку в каждом проходе.
                logger.warning(
                    "чтение по адресам недоступно (%s); перехожу на чтение "
                    "по блокам — оно медленнее и может не успевать за цепью",
                    exc,
                )
                self._scan_mode = self.SCAN_BLOCK
            except ChainError as exc:
                # Временный сбой: режим НЕ меняем, иначе одна неудачная попытка
                # перевела бы адаптер на медленный путь до перезапуска.
                logger.warning(
                    "чтение по адресам не удалось (%s); этот проход читаю "
                    "по блокам, режим сохранён",
                    exc,
                )
                # Лимит распознаётся по ТИПУ ошибки, а не по тексту: см.
                # `RateLimited`. Текстовое правило уже один раз не сработало,
                # и это поймала проверка `TestLimitIsNotHiddenByAnotherProvider`.
                if isinstance(exc, RateLimited):
                    # А вот ЛИМИТ узла — не повод читать блоками. Чтение блоков
                    # делает запрос на каждый блок, то есть один лимит
                    # превращается в десятки запросов и продлевается сам собой.
                    # Проверено на живом запуске: восемь ответов 429 за секунду
                    # именно из-за этого перехода.
                    #
                    # Пропустить проход безопасно: курсор не сдвигается, платежи
                    # из непрочитанных блоков не теряются, а следующий проход
                    # придёт через пятнадцать секунд.
                    logger.warning(
                        "узел просит подождать (лимит запросов): пропускаю "
                        "проход, режим чтения не меняю и блоками не читаю"
                    )
                    return RangeResult(
                        events=[],
                        last_block=from_block - 1,
                        complete=False,
                        error=str(exc),
                    )

        return await self._transfers_by_block(from_block, to_block, addresses)

    async def _transfers_by_address(
        self,
        from_block: int,
        to_block: int,
        addresses: set[str] | frozenset[str],
    ) -> RangeResult:
        """Переводы по адресам: запрос на адрес вместо запроса на блок.

        Окно запроса начинается **позади** курсора — см. `_address_overlap`.
        Это не перестраховка ради перестраховки: индекс переводов наполняется
        с задержкой, и перевод, появившийся в индексе после того, как курсор
        прошёл его блок, иначе не нашёлся бы никогда. Повторная обработка
        безвредна: пара (хеш транзакции, индекс лога) та же, что в режиме
        блоков, поэтому повтор распознаётся как дубликат.
        """
        window_start = max(0, from_block - self._address_overlap)
        start_ts = await self._block_timestamp(window_start)
        end_ts = await self._block_timestamp(to_block)

        events: list[TransferEvent] = []
        seen: set[tuple[str, int]] = set()
        for address in sorted(addresses):
            rows = await self._v1_trc20(address, start_ts, end_ts)
            for row in rows:
                tx_id = str(row.get("transaction_id") or "")
                if not tx_id:
                    continue
                info = await self._transaction_info(tx_id)
                if not isinstance(info, dict):
                    continue
                block_number = int(info.get("blockNumber") or 0)
                # Фильтр по времени нестрогий и может захватить соседние блоки,
                # поэтому диапазон проверяется ещё раз по номеру блока.
                # Нижняя граница — окно позади курсора, а не сам курсор.
                if not window_start <= block_number <= to_block:
                    continue
                block_hash = (await self._block_info(block_number))[1]
                for event in parse_block_transaction_infos(
                    [info], block_number=block_number, block_hash=block_hash
                ):
                    if event.to_address != address:
                        continue
                    if event.dedup_key in seen:
                        continue
                    seen.add(event.dedup_key)
                    events.append(event)

        return RangeResult(events=events, last_block=to_block, complete=True)

    async def balances(
        self,
        addresses: set[str] | frozenset[str],
        tokens: Sequence[tuple[str, str, int]] = (),
    ) -> list[AddressBalance]:
        """Балансы адресов: монета сети и указанные токены.

        По одному запросу на адрес и на токен. Для пульта это нормально:
        адресов у сервиса единицы, и экран открывают руками, а не в цикле
        воркера.

        Монета сети показывается ВСЕГДА, даже когда на счету ноль: без TRX
        адрес не может оплатить комиссию, и «0 TRX» — это не пустая строка,
        а предупреждение.

        ТОКЕН ТОЖЕ ПОКАЗЫВАЕТСЯ ВСЕГДА, и это исправление: раньше строка
        с нулём пряталась, и адрес приёма выглядел как «0 TRX» — то есть
        как адрес для монеты сети, хотя принимает он USDT. Актив, который
        мы принимаем, обязан быть виден и с нулём.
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
                        decimals=NATIVE_DECIMALS.get(self.network, 6),
                        symbol=NATIVE_SYMBOLS.get(self.network, "?"),
                    )
                )
            except ChainError as exc:
                errors.append(f"монета сети: {exc}")

            for contract, symbol, decimals in tokens:
                try:
                    amount = await self._trc20_balance(address, contract)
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
        """Баланс монеты сети в младших единицах (sun)."""
        data = await self._call("/wallet/getaccount", {"address": address, "visible": True})
        if data is None or not isinstance(data, dict):
            # Пустой ответ у Tron означает «аккаунта ещё нет», и это честный
            # ноль. А вот отсутствие ответа нулём считать нельзя: пустой счёт
            # и сломанный узел выглядели бы одинаково.
            raise ChainError(f"getaccount вернул не объект: {data!r}")
        return int(data.get("balance") or 0)

    async def _trc20_balance(self, address: str, contract: str) -> int:
        """Баланс TRC20-токена: вызов balanceOf через узел."""
        try:
            body = b58check_decode(normalize_address(address))[1:].hex()
        except UnsupportedAddress as exc:
            raise ChainError(f"адрес не разобран: {exc}") from exc
        data = await self._call(
            "/wallet/triggerconstantcontract",
            {
                "owner_address": address,
                "contract_address": contract,
                "function_selector": "balanceOf(address)",
                "parameter": "00" * 12 + body,
                "visible": True,
            },
        )
        if not isinstance(data, dict):
            raise ChainError("неожиданный ответ triggerconstantcontract")
        results = data.get("constant_result") or []
        if not results:
            # Пустой результат означает неудачный вызов: контракт мог не
            # ответить или адрес не подойти. Это ошибка чтения, а не ноль.
            raise ChainError("контракт не вернул баланс")
        try:
            return int(str(results[0]), 16)
        except ValueError as exc:
            raise ChainError(f"баланс не разобран: {results[0]!r}") from exc

    async def _transfers_by_block(
        self,
        from_block: int,
        to_block: int,
        addresses: set[str] | frozenset[str],
    ) -> RangeResult:
        """Запасной режим: перебор блоков пачками."""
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

    async def native_transfers_in_range(
        self,
        from_block: int,
        to_block: int,
        addresses: set[str] | frozenset[str],
    ) -> list[TransferEvent]:
        """Нативные переводы TRX на указанные адреса.

        Нужны не для зачисления — ими платить нельзя, — а чтобы **не молчать**.
        Плательщик может отправить TRX вместо USDT, и это не редкость:
        на живом тесте так и произошло. Прежнее поведение было опаснее самой
        ошибки: перевод приходил на адрес, инвойс оставался неоплаченным,
        и нигде не появлялось ни строчки — ни в логе, ни в очереди ручной
        привязки. Мерчант видел «деньги не пришли», хотя деньги пришли.

        Возвращаются события с признаком `NATIVE_CONTRACT` вместо контракта:
        у нативного перевода контракта нет, а поле обязательное. В реестре
        активов такого контракта нет, поэтому зачислить его нельзя by design.
        """
        if not addresses:
            return []
        if to_block < from_block:
            return []
        if self._scan_mode != self.SCAN_ADDRESS:
            # В блочном режиме адресный узел не трогаем. Причина прямая:
            # этот режим включают как раз тогда, когда адресные методы
            # упёрлись в суточную квоту, — и стучаться туда за монетой сети
            # значит продлевать лимит ради дополнительной функции.
            #
            # Честная цена: в блочном режиме переводы монеты сети (TRX)
            # не замечаются вовсе. Это осознанный размен, а не недосмотр:
            # платежи токенами важнее предупреждения об ошибке плательщика,
            # и в этом режиме мы не молчим о платежах, а молчим только
            # о неверной монете. Как только режим вернётся к адресному,
            # поиск монеты сети снова заработает сам.
            logger.debug(
                "блочный режим: поиск переводов монеты сети пропущен, "
                "чтобы не расходовать квоту адресного узла"
            )
            return []

        window_start = max(0, from_block - self._address_overlap)
        start_ts = await self._block_timestamp(window_start)
        end_ts = await self._block_timestamp(to_block)

        events: list[TransferEvent] = []
        for address in sorted(addresses):
            try:
                rows = await self._v1_pages(
                    f"/v1/accounts/{address}/transactions",
                    {
                        "only_to": "true",
                        "only_confirmed": "true",
                        "min_timestamp": start_ts,
                        "max_timestamp": end_ts,
                        "limit": self._v1_page_size,
                    },
                )
            except ChainError as exc:
                # Ошибка чтения здесь не должна прерывать проход: поиск монет
                # идёт в том же проходе, что и платежи, а без сдвига курсора
                # матчер перечитывал бы те же блоки и перестал находить ЛЮБЫЕ
                # платежи. Раньше исключение отсюда роняло весь проход.
                logger.warning(
                    "поиск переводов монеты сети остановлен на адресе %s: %s. "
                    "Платежи токенами это не затрагивает",
                    address,
                    exc,
                )
                continue
            for row in rows:
                if not isinstance(row, dict):
                    continue
                for event in self._decode_native(row, address, window_start, to_block):
                    if event.to_address != address:
                        continue  # перевод не на тот адрес, о котором спрашивали
                    events.append(event)
        return events

    def _decode_native(
        self, row: dict, address: str, from_block: int, to_block: int
    ) -> list[TransferEvent]:
        """Разобрать один ответ v1: нужны только успешные TransferContract."""
        block_number = row.get("blockNumber")
        if not isinstance(block_number, int):
            return []
        if not from_block <= block_number <= to_block:
            return []
        for ret in row.get("ret") or []:
            if ret.get("contractRet") not in (None, "SUCCESS"):
                return []  # перевод не состоялся
        tx_id = str(row.get("txID") or "")
        if not tx_id:
            return []
        raw_data = row.get("raw_data") or {}
        events: list[TransferEvent] = []
        for contract in raw_data.get("contract") or []:
            if contract.get("type") != "TransferContract":
                continue  # не нативный перевод: вызов контракта и прочее
            value = (contract.get("parameter") or {}).get("value") or {}
            amount = value.get("amount")
            owner = value.get("owner_address")
            recipient_raw = value.get("to_address")
            if not amount or not owner or not recipient_raw:
                continue
            try:
                # Получатель берётся ИЗ ПЕРЕВОДА, а не из запрошенного адреса.
                # Иначе фильтр «перевод не на наш адрес» перестал бы работать:
                # получателем всегда оказывался бы тот, кого мы спросили.
                recipient = normalize_address(str(recipient_raw))
                sender = normalize_address(str(owner))
            except UnsupportedAddress:
                continue
            events.append(
                TransferEvent(
                    network=self.network,
                    contract=NATIVE_CONTRACT,
                    from_address=sender,
                    to_address=recipient,
                    amount_raw=int(amount),
                    tx_hash=tx_id,
                    # У нативного перевода логов нет вовсе, поэтому индекс
                    # всегда нулевой. Столкновения с токен-переводом быть
                    # не может: у транзакции один тип контракта.
                    log_index=0,
                    block_number=block_number,
                    block_hash=None,
                )
            )
        return events


    async def _get(self, path: str, params: dict) -> object:
        """GET к TronGrid v1: другой API и другой формат ответа, чем у узла."""
        last_error: Exception | None = None
        unsupported = 0
        limited = False
        for offset in range(len(self._urls)):
            index = (self._preferred + offset) % len(self._urls)
            url = self._urls[index].rstrip("/") + path
            try:
                async with httpx.AsyncClient(
                    timeout=self._timeout, transport=self._transport
                ) as client:
                    response = await client.get(
                        url, params=params, headers=self._headers(url)
                    )
                    if response.status_code in (404, 405, 501):
                        # Не «сломалось», а «здесь такого нет»: это признак
                        # узла без v1, а не сбоя.
                        last_error = TronV1Unsupported(f"{url} не поддерживает {path}")
                        unsupported += 1
                        continue
                    if response.status_code == 429:
                        # ЛИМИТ — отдельный случай, а не «сбой»: вызывающий
                        # решает по ТИПУ ошибки. При лимите проход пропускается,
                        # а не читается блоками (запрос на каждый блок продлил бы
                        # лимит), поэтому ошибка обязана донести причину.
                        #
                        # Квота TronGrid считается по методам: адресные
                        # `/v1/accounts/…` могут упереться в лимит, пока обычные
                        # методы узла ещё отвечают. Тогда сюда доходят именно
                        # с лимитом — раньше он выглядел обычным сбоем, и проход
                        # уходил читать блоки.
                        limited = True
                        last_error = ChainError(f"{url} просит подождать (лимит запросов)")
                        continue
                    response.raise_for_status()
                    body = response.json()
            except ValueError as exc:
                # HTML вместо JSON — тоже узел без v1.
                last_error = TronV1Unsupported(f"{url} ответил не JSON")
                unsupported += 1
                continue
            except httpx.HTTPError as exc:
                last_error = exc
                continue
            if isinstance(body, dict) and body.get("success") is False:
                last_error = ChainError(f"v1 ответил неуспехом: {str(body)[:160]}")
                continue
            self._preferred = index
            return body

        # Лимит проверяется ПЕРВЫМ: причину нельзя скрыть ответом соседнего узла.
        # Если один узел просит подождать, а второй не умеет v1, правильный вывод
        # не «адресное чтение недоступно», а «узел просит подождать» — иначе
        # правило «при лимите блоками не читаем» не срабатывает вовсе.
        if limited:
            raise RateLimited(
                "TronGrid просит подождать (лимит запросов). "
                f"Последняя ошибка: {last_error}"
            ) from last_error
        if unsupported and unsupported == len(self._urls):
            raise TronV1Unsupported(f"ни один узел не поддерживает v1: {last_error}")
        raise ChainError(f"TronGrid v1 недоступен: {last_error}") from last_error

    async def _v1_trc20(
        self, address: str, min_timestamp: int, max_timestamp: int
    ) -> list[dict]:
        """Переводы TRC20 на адрес за интервал времени (миллисекунды)."""
        return await self._v1_pages(
            f"/v1/accounts/{address}/transactions/trc20",
            {
                "only_to": "true",
                "only_confirmed": "true",
                "min_timestamp": min_timestamp,
                "max_timestamp": max_timestamp,
                "limit": self._v1_page_size,
            },
        )

    async def _v1_pages(self, path: str, params: dict) -> list[dict]:
        """Прочитать ВСЕ страницы ответа v1, а не только первую.

        ЗАЧЕМ. v1 отдаёт не больше `limit` записей и продолжение
        в `meta.fingerprint`. Пока продолжение не запрашивалось, всё, что
        не поместилось в первую страницу, исчезало молча: перевод есть в цепи,
        а сервис его не видит и счёт остаётся неоплаченным. Молчаливая потеря
        платежей — ровно тот отказ, ради которого заведён весь этот проект.

        Потолок страниц защищает от бесконечного цикла при сбойном ответе,
        где `fingerprint` приходит всегда. О достижении потолка сообщается:
        предел без сообщения был бы такой же потерей, только незаметной.
        """
        rows: list[dict] = []
        fingerprint: str | None = None
        for page in range(self._max_v1_pages):
            query = dict(params)
            if fingerprint:
                query["fingerprint"] = fingerprint
            body = await self._get(path, query)
            if not isinstance(body, dict):
                break
            data = body.get("data")
            page_rows = [row for row in (data or []) if isinstance(row, dict)]
            rows.extend(page_rows)
            meta = body.get("meta")
            fingerprint = meta.get("fingerprint") if isinstance(meta, dict) else None
            if not fingerprint or not page_rows:
                return rows
        logger.warning(
            "прочитано %s страниц по адресу (%s записей) и продолжение ещё есть — "
            "часть переводов за окно не прочитана. Увеличьте предел страниц "
            "или уменьшите окно сканирования: %s",
            self._max_v1_pages,
            len(rows),
            path,
        )
        return rows

    async def _block_info(self, block_number: int) -> tuple[int, str | None]:
        """Отметка времени блока (мс) и его хеш. Кэшируется: блоки не меняются."""
        cached = self._blocks.get(block_number)
        if cached is not None:
            return cached
        data = await self._call("/wallet/getblockbynum", {"num": block_number})
        if not isinstance(data, dict):
            raise ChainError(f"getblockbynum не вернул блок {block_number}")
        raw = (data.get("block_header") or {}).get("raw_data") or {}
        stamp = raw.get("timestamp")
        if stamp is None:
            raise ChainError(f"в блоке {block_number} нет отметки времени")
        block_id = data.get("blockID")
        info = (int(stamp), str(block_id) if block_id else None)
        if len(self._blocks) < self._blocks_cache_limit:
            self._blocks[block_number] = info
        return info

    async def _block_timestamp(self, block_number: int) -> int:
        return (await self._block_info(block_number))[0]

    async def _transaction_info(self, tx_id: str) -> dict | None:
        """Информация о транзакции по её хешу, с кэшем.

        Именно отсюда берутся логи перевода: индекс говорит лишь о том, какие
        транзакции стоит посмотреть, а сумму и получателя определяем сами.
        """
        if tx_id in self._transactions:
            return self._transactions[tx_id]
        data = await self._call("/wallet/gettransactioninfobyid", {"value": tx_id})
        info = data if isinstance(data, dict) else None
        if len(self._transactions) < self._transactions_cache_limit:
            self._transactions[tx_id] = info
        return info
