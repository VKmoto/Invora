"""Адаптер сети TON: приём USDT (jetton).

Три вещи в TON устроены иначе, чем в Tron и EVM, и каждая влияет на код.

**Адрес имеет две формы.** Friendly (`EQCxE6mU…`, 48 символов base64url) и raw
(`0:B113A994…`, `workchain:hex`). Один и тот же адрес, записанный по-разному,
обязан совпасть при сопоставлении, поэтому канон здесь — **raw в нижнем
регистре**, а friendly разбирается и собирается обратно с проверкой CRC16.
Проверено на настоящем контракте USDT: обе формы сходятся в обе стороны.

**Переводы jetton адресуются не контрактом получателя, а его jetton-кошельком.**
Искать «логи блока» здесь нельзя: у каждого держателя свой кошелёк токена.
Поэтому переводы запрашиваются по адресу владельца, а ответ фильтруется
по получателю — API отдаёт и исходящие тоже.

**Комментарий к переводу.** В TON к переводу jetton можно приложить текст, и он
доезжает до получателя расшифрованным. Это родной для сети способ связать
платёж с заказом: плательщик указывает номер инвойса прямо в переводе, и
подбирать сумму с уникальным хвостом не требуется. Комментарий попадает
в `TransferEvent.comment`.

**Время вместо высоты блока.** Перебор блоков TON смысла не имеет: переводы
запрашиваются за интервал времени. Поэтому «номер блока» в координатах этого
адаптера — **время мастерчейн-блока в секундах** (`gen_utime`), а не высота.
Матчер и конфирмер об этом знать не обязаны, но тот, кто читает курсор в базе
по сети TON, должен помнить: там лежит время, а не блок. Реоргов после
финализации в TON нет, поэтому `block_hash` всегда пуст — конфирмеру
проверять нечего, и это правильно.

Источник данных — TON Center v3 (`/api/v3`). Разбор BOC-ячеек своими руками
здесь сознательно не делается: это сотни строк криптографии ради того же
результата. Взамен приходится доверять индексатору в вопросе «перевод был»;
что он был **именно нам**, проверяется по адресу получателя, а размер суммы —
из его же ответа. Для Tron мы разбираем логи сами, для TON доверяем
индексатору, и это записано здесь, чтобы не выглядело недосмотром.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import logging
import re
from collections.abc import Sequence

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

#: Канонический jetton USDT в TON. Проверено на цепи: name = "Tether USD",
#: symbol = "USD₮", decimals = 6. Адрес сверен с raw-формой, которую отдаёт
#: индексатор: EQCxE6mU… = 0:B113A994…
TON_USDT_MASTER = "0:b113a994b5024a16719f69139328eb759596c38a25f59028b146fecdc3621dfe"

WORKCHAIN_MIN = -128
WORKCHAIN_MAX = 127
ADDRESS_HEX_LENGTH = 64
#: Длина friendly-адреса в base64url без выравнивающих знаков.
FRIENDLY_LENGTH = 48

RAW_PATTERN = re.compile(r"^(-?\d{1,3}):([0-9a-fA-F]{64})$")

DEFAULT_BASE_URL = "https://toncenter.com/api/v3"


def _crc16(data: bytes) -> int:
    """CRC-16/XMODEM: контрольная сумма friendly-адреса TON."""
    crc = 0
    for byte in data:
        crc ^= byte << 8
        for _ in range(8):
            crc = ((crc << 1) ^ 0x1021) & 0xFFFF if crc & 0x8000 else (crc << 1) & 0xFFFF
    return crc


def _canonical(workchain: int, body_hex: str) -> str:
    return f"{workchain}:{body_hex.lower()}"


def parse_raw(address: str) -> str:
    """Разобрать raw-адрес `workchain:hex`."""
    matched = RAW_PATTERN.match(address.strip())
    if matched is None:
        raise UnsupportedAddress(t("err.address.ton_not_raw", address=repr(address)))
    workchain = int(matched.group(1))
    if not WORKCHAIN_MIN <= workchain <= WORKCHAIN_MAX:
        raise UnsupportedAddress(t("err.address.ton_workchain", workchain=workchain))
    return _canonical(workchain, matched.group(2))


def parse_friendly(address: str) -> str:
    """Разобрать friendly-адрес и проверить CRC16.

    Без проверки контрольной суммы опечатка в адресе превратилась бы в другой
    корректный адрес, и платёж ушёл бы не туда. Здесь это отказ.
    """
    candidate = address.strip()
    if len(candidate) != FRIENDLY_LENGTH:
        raise UnsupportedAddress(
                    t(
                        "err.address.ton_friendly_length",
                        expected=FRIENDLY_LENGTH,
                        length=len(candidate),
                    )
                )
    try:
        payload = base64.urlsafe_b64decode(candidate + "=" * (-len(candidate) % 4))
    except (binascii.Error, ValueError) as exc:
        raise UnsupportedAddress(
                    t("err.address.ton_not_base64", address=repr(address))
                ) from exc
    if len(payload) != 36:
        raise UnsupportedAddress(t("err.address.ton_payload", length=len(payload)))

    expected = int.from_bytes(payload[34:36], "big")
    actual = _crc16(payload[:34])
    if expected != actual:
        raise UnsupportedAddress(
                    t(
                        "err.address.ton_checksum",
                        expected=f"{expected:04x}",
                        actual=f"{actual:04x}",
                    )
                )

    byte_workchain = payload[1]
    workchain = byte_workchain - 256 if byte_workchain >= 128 else byte_workchain
    return _canonical(workchain, payload[2:34].hex())


def normalize_address(address: str) -> str:
    """Привести адрес TON к канону: raw в нижнем регистре."""
    if not address or not isinstance(address, str):
        raise UnsupportedAddress(t("err.address.empty"))
    candidate = address.strip()
    if ":" in candidate:
        return parse_raw(candidate)
    return parse_friendly(candidate)


def to_friendly(raw: str, *, bounceable: bool = True, testnet: bool = False) -> str:
    """Собрать friendly-адрес из raw. Нужен для показа человеку."""
    canonical = parse_raw(raw)
    workchain_raw, body_hex = canonical.split(":")
    workchain = int(workchain_raw)
    tag = (0x11 if bounceable else 0x51) | (0x80 if testnet else 0)
    payload = bytes([tag, workchain & 0xFF]) + bytes.fromhex(body_hex)
    return base64.urlsafe_b64encode(payload + _crc16(payload).to_bytes(2, "big")).decode().rstrip("=")


def decode_jetton_transfer(
    record: dict,
    *,
    network: str = "ton",
    expected_master: str | None = None,
) -> TransferEvent | None:
    """Разобрать запись перевода jetton. Возвращает None, если она не подходит.

    Отменённые переводы пропускаются: `transaction_aborted` означает, что
    транзакция не применилась, и засчитывать её как платёж нельзя.
    """
    if not isinstance(record, dict):
        return None
    if record.get("transaction_aborted"):
        return None

    try:
        master = normalize_address(str(record.get("jetton_master") or ""))
        destination = normalize_address(str(record.get("destination") or ""))
        source = normalize_address(str(record.get("source") or ""))
    except UnsupportedAddress:
        return None

    if expected_master is not None and master != normalize_address(expected_master):
        return None

    try:
        amount_raw = int(str(record.get("amount") or "0"))
    except ValueError:
        return None
    if amount_raw <= 0:
        return None

    tx_hash = _transaction_hash(record)
    if not tx_hash:
        return None

    try:
        block_number = int(str(record.get("transaction_now") or "0"))
    except ValueError:
        block_number = 0

    return TransferEvent(
        network=network,
        contract=master,
        from_address=source,
        to_address=destination,
        amount_raw=amount_raw,
        tx_hash=tx_hash,
        # Одна транзакция в TON несёт один перевод jetton: индекса лога,
        # как в Tron или EVM, здесь не существует.
        log_index=0,
        block_number=block_number,
        block_hash=None,
        comment=_comment(record),
    )


def _comment(record: dict) -> str | None:
    """Текст комментария из forward payload, если он там есть."""
    decoded = record.get("decoded_forward_payload")
    if isinstance(decoded, dict):
        text = decoded.get("comment")
        if isinstance(text, str) and text.strip():
            return text.strip()
    return None


def _transaction_hash(record: dict) -> str:
    """Хеш транзакции в hex.

    Индексатор отдаёт base64; в hex его удобнее показывать и сравнивать
    с обозревателем.
    """
    raw = str(record.get("transaction_hash") or "")
    if not raw:
        return ""
    try:
        return base64.b64decode(raw + "=" * (-len(raw) % 4)).hex()
    except (binascii.Error, ValueError):
        return raw


def decode_native_transfer(
    record: dict, *, owner: str, network: str = "ton"
) -> TransferEvent | None:
    """Поступление монеты сети (TON) на наш адрес, если оно было.

    Зачислить его нельзя: принимать плату монетой сети мы не умеем, в реестре
    активов такого контракта нет. Но и молчать нельзя — плательщик мог
    отправить TON вместо USDT, и тогда деньги ушли на адрес приёма, а сервис
    не сказал об этом ни строчки.

    Разбирается ответ индексатора на запрос истории переводов адреса. Поля
    читаются терпимо к форме: индексатор отдаёт их и вложенно, и с разными
    именами для одного и того же (hash встречается и в транзакции, и в самом
    сообщении). Строгость здесь была бы вредна: не разобранный перевод — это
    ровно то молчание, от которого мы уходим.

    Отсеиваются два случая, и оба важны:
      * сообщение с ненулевым опкодом — это вызов контракта, а не платёж
        человеком. Именно так выглядит уведомление о переводе jetton: вместе
        с токеном на адрес приходит немного TON на комиссию, и принимать это
        за «платёж монетой сети» значило бы шуметь на каждом платеже;
      * получатель не наш адрес — индексатор отдаёт историю счёта целиком,
        включая исходящие.
    """
    message = record.get("in_msg")
    if not isinstance(message, dict):
        return None

    destination = message.get("destination")
    if not destination:
        return None
    try:
        recipient = normalize_address(str(destination))
    except UnsupportedAddress:
        return None
    if recipient != owner:
        return None

    opcode = message.get("opcode")
    if isinstance(opcode, int) and opcode != 0:
        return None

    try:
        amount_raw = int(str(message.get("value") or "0"))
    except ValueError:
        return None
    if amount_raw <= 0:
        return None

    tx_hash = _message_hash(record, message)
    if not tx_hash:
        return None

    return TransferEvent(
        network=network,
        contract=NATIVE_CONTRACT,
        from_address=str(message.get("source") or ""),
        to_address=owner,
        amount_raw=amount_raw,
        tx_hash=tx_hash,
        # Нативный перевод в TON приходит отдельной транзакцией, поэтому ноль
        # здесь ни с чем не совпадёт (см. `NATIVE_LOG_INDEX`).
        log_index=0,
        block_number=_message_time(record),
        block_hash=None,
        comment=_message_comment(message),
    )


def _message_hash(record: dict, message: dict) -> str:
    """Хеш транзакции в hex: индексатор отдаёт base64 в разных полях."""
    for source in (
        message.get("hash"),
        record.get("hash"),
        record.get("transaction_hash"),
        (record.get("transaction_id") or {}).get("hash")
        if isinstance(record.get("transaction_id"), dict)
        else None,
    ):
        if not source:
            continue
        raw = str(source)
        try:
            return base64.b64decode(raw + "=" * (-len(raw) % 4)).hex()
        except (binascii.Error, ValueError):
            return raw
    return ""


def _message_time(record: dict) -> int:
    """Время транзакции: у нас оно играет роль высоты цепи."""
    for field in ("now", "utime", "created_at"):
        try:
            value = int(str(record.get(field) or "0"))
        except ValueError:
            continue
        if value > 0:
            return value
    return 0


def _message_comment(message: dict) -> str | None:
    """Текст, приложенный к переводу, если он есть.

    У перевода монеты комментарий лежит не там, где у jetton: не в
    `decoded_forward_payload`, а в содержимом сообщения. Текст приходит
    закодированным, поэтому декодируется; не получилось — комментария нет.
    """
    content = message.get("message_content")
    if not isinstance(content, dict):
        return None
    comment = content.get("comment")
    if isinstance(comment, str) and comment.strip():
        return comment.strip()
    text = content.get("text")
    if not isinstance(text, str) or not text:
        return None
    try:
        decoded = base64.b64decode(text + "=" * (-len(text) % 4)).decode("utf-8")
    except (binascii.Error, ValueError, UnicodeDecodeError):
        return None
    return decoded.strip() or None


class TonClient:
    """Клиент TON Center с контрактом адаптера сети.

    «Номер блока» здесь — время мастерчейн-блока в секундах (см. docstring
    модуля). Это осознанный размен: перебор блоков шарда в TON бессмысленен,
    а переводы запрашиваются за интервал времени.
    """

    network = "ton"

    def __init__(
        self,
        base_url: str = DEFAULT_BASE_URL,
        *,
        api_key: str | None = None,
        jetton_masters: set[str] | frozenset[str] | None = None,
        timeout: float = 20.0,
        transport: httpx.AsyncBaseTransport | None = None,
        page_size: int = 100,
        max_pages: int = 20,
        overlap_seconds: int = 900,
        attempts: int = 3,
        retry_pause: float = 1.0,
    ) -> None:
        if not base_url:
            raise ChainError("не задан адрес TON API")
        self._base_url = base_url.rstrip("/")
        self._api_key = api_key
        self._masters = {
            normalize_address(item) for item in (jetton_masters or {TON_USDT_MASTER})
        }
        self._timeout = timeout
        self._transport = transport
        self._page_size = max(1, min(page_size, 1000))
        self._max_pages = max(1, max_pages)
        self._overlap = max(0, overlap_seconds)
        self._attempts = max(1, attempts)
        self._retry_pause = max(0.0, retry_pause)

    def normalize_address(self, address: str) -> str:
        return normalize_address(address)

    def _headers(self) -> dict[str, str]:
        headers = {"Accept": "application/json"}
        if self._api_key:
            headers["X-API-Key"] = self._api_key
        return headers

    async def _get(self, path: str, params: dict | None = None) -> object:
        """GET к TON API с повтором на временных сбоях.

        Повтор здесь не украшение. TON Center отвечает неравномерно: в замерах
        обычное время ответа 3.4-3.9 с, но под нагрузкой запрос повисает и
        обрывается по таймауту. Без повтора один такой обрыв срывает весь
        проход, и платежи в нём не находятся — при том, что данные целы
        и следующий проход их увидит. Курсор при этом не двигается, так что
        потери нет, но время теряется, а платёж ждёт лишний круг.

        Повторяются только транспортные сбои и ответы 5xx. Ошибка вида
        «неверный параметр» повторяться не должна: она не пройдёт и со второго
        раза, а время займёт.
        """
        last: Exception | None = None
        for attempt in range(self._attempts):
            try:
                async with httpx.AsyncClient(
                    timeout=self._timeout, transport=self._transport
                ) as client:
                    response = await client.get(
                        self._base_url + path, params=params, headers=self._headers()
                    )
                if response.status_code >= 500:
                    last = ChainError(f"TON API ответил {response.status_code}")
                    if attempt + 1 < self._attempts:
                        await asyncio.sleep(self._retry_pause)
                        continue
                    raise last
                response.raise_for_status()
                body = response.json()
            except (httpx.HTTPError, ValueError) as exc:
                # У сетевых исключений httpx текст бывает пустым (например,
                # у ReadTimeout), и тогда сообщение «TON API недоступен: »
                # не говорит ничего. Поэтому подставляется имя класса:
                # разбирать инцидент по пустой строке невозможно.
                last = ChainError(
                    f"TON API недоступен: {str(exc) or type(exc).__name__}"
                )
                if attempt + 1 < self._attempts:
                    await asyncio.sleep(self._retry_pause)
                    continue
                raise last from exc

            if isinstance(body, dict) and body.get("error"):
                raise ChainError(f"TON API вернул ошибку: {str(body)[:200]}")
            return body

        raise last or ChainError("TON API недоступен")

    async def latest_block(self) -> int:
        """Время последнего мастерчейн-блока (unix, секунды)."""
        data = await self._get("/masterchainInfo")
        if not isinstance(data, dict):
            raise ChainError("неожиданный ответ masterchainInfo")
        last = data.get("last") or {}
        stamp = last.get("gen_utime")
        if stamp is None:
            raise ChainError("в masterchainInfo нет gen_utime")
        return int(stamp)

    async def block_hash(self, block_number: int) -> str | None:
        """Хеша нет: после финализации блоки TON не заменяются.

        Конфирмер использует пустой ответ как «проверять нечего» и не считает
        это реорганизацией — для TON это верное поведение.
        """
        return None

    async def transfers_in_range(
        self,
        from_block: int,
        to_block: int,
        addresses: set[str] | frozenset[str],
    ) -> RangeResult:
        """Переводы jetton на указанные адреса за интервал времени.

        `from_block` и `to_block` — время в секундах (см. docstring модуля).
        Границы включительные: перевод ровно на границе попадёт в оба прохода,
        и это безопаснее пропуска. Повтор отсекает идемпотентность по
        `(tx_hash, log_index)`.

        Окно начинается **позади** курсора (см. `overlap_seconds`). Причина
        та же, что у Tron: индекс переводов наполняется с задержкой, и перевод,
        появившийся в нём после того, как курсор прошёл его время, иначе
        не нашёлся бы никогда. Повторная обработка безопасна.
        """
        if not addresses or to_block < from_block:
            return RangeResult(last_block=from_block - 1, complete=True)

        window_start = max(0, from_block - self._overlap)
        normalized = sorted({normalize_address(item) for item in addresses})
        events: list[TransferEvent] = []
        seen: set[tuple[str, int]] = set()
        complete = True
        error: str | None = None

        for address in normalized:
            try:
                found = await self._transfers_for(address, window_start, to_block)
            except ChainError as exc:
                complete = False
                error = str(exc)
                break
            for event in found:
                # Индексатор отдаёт и исходящие: получатель обязан совпасть.
                if event.to_address != address:
                    continue
                if event.dedup_key in seen:
                    continue
                seen.add(event.dedup_key)
                events.append(event)

        return RangeResult(
            events=events,
            last_block=to_block if complete else from_block - 1,
            complete=complete,
            error=error,
        )

    async def balances(
        self,
        addresses: set[str] | frozenset[str],
        tokens: Sequence[tuple[str, str, int]] = (),
    ) -> list[AddressBalance]:
        """Балансы адресов: монета сети и указанные jetton.

        ОСТОРОЖНО С ПАРАМЕТРОМ ФИЛЬТРА, здесь он не тот же, что при чтении
        переводов. У `/jetton/transfers` фильтр называется `jetton_master`
        и работает. У `/jetton/wallets` параметр `jetton_master` МОЛЧА
        ИГНОРИРУЕТСЯ: узел возвращает все кошельки владельца. Проверено
        запросом — с `jetton_master` вернулось шесть разных монет, и первая
        из них чужая. Если бы мы взяли её за USDT, на экране оказался бы
        баланс постороннего токена. Рабочий параметр — `jetton_address`.

        И всё равно результат проверяется на стороне клиента: молча
        проигнорированный параметр не должен превращаться в неверное число.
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
                        decimals=NATIVE_DECIMALS.get(self.network, 9),
                        symbol=NATIVE_SYMBOLS.get(self.network, "?"),
                    )
                )
            except ChainError as exc:
                errors.append(f"монета сети: {exc}")

            for contract, symbol, decimals in tokens:
                try:
                    amount = await self._jetton_balance(address, contract)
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
        """Баланс монеты сети в нанотонах."""
        data = await self._get("/accountStates", {"address": address})
        accounts = data.get("accounts") if isinstance(data, dict) else None
        if not accounts:
            # Аккаунта ещё нет: это ноль, а не ошибка чтения.
            return 0
        balance = accounts[0].get("balance")
        if balance is None:
            raise ChainError("в accountStates нет баланса")
        return int(balance)

    async def _jetton_balance(self, address: str, contract: str) -> int:
        """Баланс jetton: кошелёк владельца по конкретному контракту."""
        data = await self._get(
            "/jetton/wallets",
            {"owner_address": address, "jetton_address": contract, "limit": 10},
        )
        rows = data.get("jetton_wallets") if isinstance(data, dict) else None
        wanted = normalize_address(contract)
        for row in rows or []:
            if not isinstance(row, dict):
                continue
            # Проверка обязательна: если узел проигнорирует фильтр, здесь
            # окажется чужая монета, и её баланс нельзя показывать как наш.
            if normalize_address(str(row.get("jetton"))) != wanted:
                continue
            return int(row.get("balance") or 0)
        return 0

    async def _transfers_for(
        self, address: str, from_utime: int, to_utime: int
    ) -> list[TransferEvent]:
        """Переводы по одному адресу, с постраничным перебором."""
        events: list[TransferEvent] = []
        for master in sorted(self._masters):
            offset = 0
            for _ in range(self._max_pages):
                data = await self._get(
                    "/jetton/transfers",
                    {
                        "owner_address": address,
                        "jetton_master": master,
                        "start_utime": from_utime,
                        "end_utime": to_utime,
                        "limit": self._page_size,
                        "offset": offset,
                        "sort": "asc",
                    },
                )
                rows = (data or {}).get("jetton_transfers") or [] if isinstance(data, dict) else []
                for row in rows:
                    event = decode_jetton_transfer(row, expected_master=master)
                    if event is not None:
                        events.append(event)
                if len(rows) < self._page_size:
                    break
                offset += self._page_size
        return events

    async def native_transfers_in_range(
        self,
        from_block: int,
        to_block: int,
        addresses: set[str] | frozenset[str],
    ) -> list[TransferEvent]:
        """Поступления монеты сети (TON) на указанные адреса.

        Нужны не для зачисления — платить монетой сети мы не умеем, — а чтобы
        не молчать: плательщик может отправить TON вместо USDT, и тогда деньги
        ушли на адрес приёма, а сервис не сказал об этом ни строчки.

        Запрашивается история переводов адреса за окно времени: в TON высота
        цепи — это время (см. docstring модуля), поэтому и границы здесь
        в секундах, как и у переводов jetton. Стоимость — один запрос
        на адрес за проход, плюс страницы.
        """
        if not addresses:
            return []
        if to_block < from_block:
            return []

        window_start = max(0, from_block - self._overlap)
        events: list[TransferEvent] = []

        for address in sorted({normalize_address(item) for item in addresses}):
            offset = 0
            for _ in range(self._max_pages):
                try:
                    data = await self._get(
                        "/transactions",
                        {
                            "account": address,
                            "start_utime": window_start,
                            "end_utime": to_block,
                            "limit": self._page_size,
                            "offset": offset,
                            "sort": "asc",
                        },
                    )
                except ChainError as exc:
                    # Ошибка чтения здесь не должна прерывать проход: поиск
                    # монет идёт в том же проходе, что и платежи, а без сдвига
                    # курсора матчер перечитывал бы те же блоки и перестал
                    # находить ЛЮБЫЕ платежи (см. `RangeResult.complete`).
                    logger.warning(
                        "поиск переводов монеты сети остановлен на адресе %s: %s. "
                        "Платежи токенами это не затрагивает",
                        address,
                        exc,
                    )
                    break
                rows = (
                    (data or {}).get("transactions") or []
                    if isinstance(data, dict)
                    else []
                )
                for row in rows:
                    if not isinstance(row, dict):
                        continue
                    event = decode_native_transfer(row, owner=address)
                    if event is not None:
                        events.append(event)
                if len(rows) < self._page_size:
                    break
                offset += self._page_size
        return events
