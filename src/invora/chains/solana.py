"""Solana: переводы SPL-токенов на адреса мерчантов.

ЧЕТЫРЕ ОСОБЕННОСТИ, из-за которых адаптер устроен именно так.

1. **Блоки не перебираются.** Solana выдаёт слот примерно каждые 400 мс, то
   есть порядка двухсот тысяч слотов в сутки. Перебор бессмыслен даже
   теоретически, поэтому переводы спрашиваются ПО АДРЕСАМ: сначала список
   подписей адреса (`getSignaturesForAddress`), затем разбор тех транзакций,
   которые попали в окно. Один запрос на адрес за проход вместо запроса
   на каждый блок — тот же принцип, что в TON и Tron.

2. **Сумма берётся из изменения баланса токен-счёта**, а не из инструкций.
   Перевести токены можно по-разному: `transfer`, `transferChecked`, через
   программу-посредника, через счёт, создаваемый в той же транзакции. Разбор
   инструкций пропустил бы часть способов и потерял бы платежи. Разница
   `postTokenBalances - preTokenBalances` ловит их все.

3. **Счёт получателя может появиться впервые именно в этой транзакции.**
   Проверено на живых данных: у первого перевода новому получателю записи
   в `preTokenBalances` нет вовсе. Поэтому разница считается по ИНДЕКСУ счёта,
   а отсутствие записи «до» означает ноль, а не ошибку.

4. **Комментарий есть.** В Solana работает программа memo: плательщик может
   приложить к переводу текст, и он доезжает до получателя. Это родной способ
   связать платёж с заказом — надёжнее подбора уникальной суммы. Поле
   `comment` заполняется, если memo в транзакции есть. Полезно знать: в Tron
   и EVM такого нет, там остаётся только сумма с хвостом.

ЧЕГО ЗДЕСЬ НЕТ. Хеша блока нет: слоты в Solana могут пропускаться, а после
финализации блоки не заменяются, поэтому конфирмеру нечего сверять, и пустой
хеш для него означает «проверять нечего» (так же, как в TON).
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Sequence
from dataclasses import dataclass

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

logger = logging.getLogger(__name__)

#: Контракты монет Solana. Значения сверены с цепью: владелец — программа
#: SPL Token, decimals = 6. Важное для мерчанта: у обеих монет ЕСТЬ право
#: заморозки (freeze authority), то есть эмитент может заморозить конкретный
#: счёт, и платёж по нему не пройдёт. Это риск контрагента, а не наш: ключей
#: от адреса у нас нет, и повлиять на это мы не можем.
USDC_MINT = "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v"
USDT_MINT = "Es9vMFrzaCERmJfrF4H2FYD4KCoNkY11McCe8BenwNYB"

#: Программа memo: текст, приложенный к переводу. В разобранном виде
#: инструкция приходит с program = "spl-memo", а сам текст лежит в parsed.
MEMO_PROGRAMS = {
    "spl-memo",
    "MemoSq4gqABAXKb96qnH8TysNcWxMyWCqXgDLGmfcHr",
    "Memo1UhkJRfHyvLMcVucJwxXeuD728EqVDDwQDxFMNo",
}

DEFAULT_BASE_URL = "https://api.mainnet-beta.solana.com"

ALPHABET = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"


def b58decode(value: str) -> bytes:
    number = 0
    for char in value:
        index = ALPHABET.find(char)
        if index < 0:
            raise UnsupportedAddress(t("err.address.solana_char", char=repr(char)))
        number = number * 58 + index
    raw = number.to_bytes((number.bit_length() + 7) // 8, "big") if number else b""
    # Ведущие единицы в base58 — это ведущие нулевые байты.
    padding = len(value) - len(value.lstrip("1"))
    return b"\x00" * padding + raw


def b58encode(payload: bytes) -> str:
    number = int.from_bytes(payload, "big")
    out = ""
    while number:
        number, remainder = divmod(number, 58)
        out = ALPHABET[remainder] + out
    padding = len(payload) - len(payload.lstrip(b"\x00"))
    return "1" * padding + out


def normalize_address(address: str) -> str:
    """Каноническая форма адреса Solana.

    У адреса ровно одна форма — base58 из 32 байт, поэтому «нормализация»
    здесь означает ПРОВЕРКУ: опечатка почти наверняка даст неверную длину,
    а неверный адрес — это платёж не тому. Двойных форм, как в TON, нет.
    """
    candidate = (address or "").strip()
    if not candidate:
        raise UnsupportedAddress(t("err.address.empty_solana"))
    try:
        raw = b58decode(candidate)
    except UnsupportedAddress:
        raise
    if len(raw) != 32:
        raise UnsupportedAddress(
                    t(
                        "err.address.solana_length",
                        length=len(raw),
                        address=repr(candidate),
                    )
                )
    return candidate


def extract_memo(transaction: dict) -> str | None:
    """Текст, приложенный плательщиком к переводу, если он есть."""
    message = (transaction.get("transaction") or {}).get("message") or {}
    for instruction in message.get("instructions") or []:
        program = instruction.get("program")
        if program in MEMO_PROGRAMS:
            text = instruction.get("parsed")
            if isinstance(text, str) and text.strip():
                return text
    return None


@dataclass(frozen=True, slots=True)
class TokenDelta:
    """Изменение баланса токен-счёта внутри одной транзакции."""

    account_index: int
    mint: str
    owner: str | None
    delta: int


def token_deltas(transaction: dict) -> list[TokenDelta]:
    """Изменения балансов всех токен-счетов транзакции.

    Считается по индексу счёта, а не по владельцу: у одного владельца может
    быть несколько токен-счетов одной монеты, и складывать их «по владельцу»
    значило бы путать приход с переводом между своими же счетами.
    """
    meta = transaction.get("meta") or {}
    if meta.get("err"):
        return []  # транзакция не состоялась: денег никто не двигал

    before: dict[int, int] = {}
    for entry in meta.get("preTokenBalances") or []:
        index = entry.get("accountIndex")
        amount = (entry.get("uiTokenAmount") or {}).get("amount")
        if isinstance(index, int) and amount is not None:
            before[index] = int(amount)

    deltas: list[TokenDelta] = []
    for entry in meta.get("postTokenBalances") or []:
        index = entry.get("accountIndex")
        amount = (entry.get("uiTokenAmount") or {}).get("amount")
        mint = entry.get("mint")
        if not isinstance(index, int) or amount is None or not mint:
            continue
        # Отсутствие записи «до» — не ошибка: счёт мог быть создан этой же
        # транзакцией. Это обычный случай для первого платежа новому адресу,
        # проверено на живых данных.
        deltas.append(
            TokenDelta(
                account_index=index,
                mint=str(mint),
                owner=str(entry["owner"]) if entry.get("owner") else None,
                delta=int(amount) - before.get(index, 0),
            )
        )
    # Счета, закрытые в этой транзакции, в postTokenBalances не попадают,
    # но их обнуление тоже изменение: учитываем как минус.
    for index, amount in before.items():
        if not any(delta.account_index == index for delta in deltas):
            deltas.append(
                TokenDelta(account_index=index, mint="", owner=None, delta=-amount)
            )
    return deltas


def transfers_from_transaction(
    transaction: dict,
    *,
    owner: str,
    mints: set[str],
    network: str = "solana",
) -> list[TransferEvent]:
    """Переводы на адрес `owner` по данным одной транзакции."""
    slot = transaction.get("slot")
    signature = transaction.get("transaction", {}).get("signatures", [None])[0]
    if not isinstance(slot, int) or not signature:
        return []

    deltas = token_deltas(transaction)
    memo = extract_memo(transaction)
    events: list[TransferEvent] = []

    for delta in deltas:
        if delta.delta <= 0 or delta.owner != owner:
            continue
        if delta.mint and delta.mint not in mints:
            continue
        # Отправитель — владелец счёта, у которого убыло по той же монете.
        sender = next(
            (
                other.owner
                for other in deltas
                if other.delta < 0
                and other.mint == delta.mint
                and other.owner
                and other.owner != owner
            ),
            None,
        )
        events.append(
            TransferEvent(
                network=network,
                contract=delta.mint,
                from_address=sender or "",
                to_address=owner,
                amount_raw=delta.delta,
                tx_hash=str(signature),
                # Индекс счёта в списке балансов: устойчив для одной и той же
                # транзакции, поэтому годится как часть ключа идемпотентности.
                log_index=delta.account_index,
                block_number=slot,
                block_hash=None,
                comment=memo,
            )
        )
    return events


@dataclass(frozen=True, slots=True)
class NativeDelta:
    """Изменение баланса монеты сети (SOL) у одного счёта транзакции."""

    pubkey: str
    delta: int


def account_keys(transaction: dict) -> list[str]:
    """Публичные ключи счетов транзакции по порядку — как их нумерует meta.

    Порядок здесь не деталь: массивы `preBalances` и `postBalances` ссылаются
    на счета именно по номеру в этом списке, а не по адресу.
    """
    message = (transaction.get("transaction") or {}).get("message") or {}
    keys: list[str] = []
    for entry in message.get("accountKeys") or []:
        pubkey = entry.get("pubkey") if isinstance(entry, dict) else entry
        keys.append(str(pubkey) if pubkey else "")
    return keys


def native_deltas(transaction: dict) -> list[NativeDelta]:
    """Изменения баланса монеты сети по каждому счёту транзакции.

    Перевод монеты в Solana не оставляет ни лога, ни отдельной записи: след
    один — разница между балансом до и после. Приём тот же, что и для токенов,
    только массив другой (`preBalances`/`postBalances` вместо токен-счетов).
    """
    meta = transaction.get("meta") or {}
    if meta.get("err"):
        return []  # транзакция не состоялась: денег никто не двигал

    before = meta.get("preBalances")
    after = meta.get("postBalances")
    if not isinstance(before, list) or not isinstance(after, list):
        return []

    deltas: list[NativeDelta] = []
    for index, key in enumerate(account_keys(transaction)):
        if index >= len(before) or index >= len(after):
            break
        was, became = before[index], after[index]
        if not isinstance(was, int) or not isinstance(became, int):
            continue
        if became != was:
            deltas.append(NativeDelta(pubkey=key, delta=became - was))
    return deltas


def native_transfers_from_transaction(
    transaction: dict, *, owner: str, network: str = "solana"
) -> list[TransferEvent]:
    """Поступление монеты сети на адрес приёма, если оно было.

    Зачислить его нельзя: принимать плату монетой сети мы не умеем — в реестре
    активов такого контракта нет. Но молчать нельзя тем более: плательщик мог
    отправить SOL вместо USDT, и тогда деньги ушли на адрес приёма, а сервис
    не сказал об этом ни строчки.

    Тонкость, которую видно только из устройства Solana: когда на наш адрес
    ВПЕРВЫЕ приходит токен, сеть создаёт для него токен-счёт и кладёт на него
    аренду — несколько тысячных SOL. Это тоже «поступление монеты сети»,
    но ошибочным платежом оно не является. Поэтому о переводе монеты
    сообщается только тогда, когда в той же транзакции нам не приходило
    токенов.
    """
    slot = transaction.get("slot")
    signature = transaction.get("transaction", {}).get("signatures", [None])[0]
    if not isinstance(slot, int) or not signature:
        return []

    deltas = token_deltas(transaction)
    if any(delta.delta > 0 and delta.owner == owner for delta in deltas):
        return []  # это оплата токеном; монета пришла попутно (аренда счёта)

    native = native_deltas(transaction)
    received = sum(
        delta.delta for delta in native if delta.pubkey == owner and delta.delta > 0
    )
    if received <= 0:
        return []

    # Отправитель — тот, у кого убыло больше всех: так подпись транзакции
    # не путается с получателем комиссии.
    payer = min(native, key=lambda delta: delta.delta, default=None)

    return [
        TransferEvent(
            network=network,
            contract=NATIVE_CONTRACT,
            from_address=payer.pubkey if payer is not None and payer.delta < 0 else "",
            to_address=owner,
            amount_raw=received,
            tx_hash=str(signature),
            # Минус единица не может совпасть с настоящим индексом счёта:
            # они начинаются с нуля (см. `NATIVE_LOG_INDEX`).
            log_index=NATIVE_LOG_INDEX,
            block_number=slot,
            block_hash=None,
            comment=extract_memo(transaction),
        )
    ]


class SolanaClient:
    """Клиент Solana RPC с контрактом адаптера сети.

    «Номер блока» здесь — номер слота (см. docstring модуля).
    """

    network = "solana"

    #: Потолок подписей за один запрос: больше узел не отдаёт.
    DEFAULT_SIGNATURE_LIMIT = 100
    #: Сколько слотов назад перечитывать окно. Solana выдаёт слот примерно
    #: каждые 400 мс, поэтому 2000 слотов — это около тринадцати минут.
    #:
    #: Запас нужен из-за того, что список подписей у адреса пополняется
    #: с задержкой: транзакция уже в цепи, а в списке её ещё нет. Без запаса
    #: перевод, появившийся в списке после того, как курсор прошёл его слот,
    #: не нашёлся бы никогда. Повтор безопасен: ключ идемпотентности —
    #: пара (подпись, индекс счёта) — не меняется.
    DEFAULT_OVERLAP_SLOTS = 2_000
    DEFAULT_ATTEMPTS = 3

    #: Максимальная версия формата транзакции, которую мы умеем читать.
    #:
    #: Параметр обязателен: без него узел отказывается отдавать версионные
    #: транзакции вовсе. Значение 1, а не 0, потому что в цепи встречаются
    #: транзакции версии 1, и на нуле узел отвечает «Transaction version (1)
    #: is not supported». Проверено запросом к цепи.
    SUPPORTED_TX_VERSION = 1

    def __init__(
        self,
        rpc_urls: list[str] | str,
        *,
        mints: set[str] | frozenset[str] | None = None,
        timeout: float = 20.0,
        transport: httpx.AsyncBaseTransport | None = None,
        signature_limit: int = DEFAULT_SIGNATURE_LIMIT,
        max_pages: int = 5,
        overlap_slots: int = DEFAULT_OVERLAP_SLOTS,
        attempts: int = DEFAULT_ATTEMPTS,
        retry_pause: float = 1.0,
    ) -> None:
        urls = [rpc_urls] if isinstance(rpc_urls, str) else list(rpc_urls)
        urls = [url.strip() for url in urls if url and url.strip()]
        if not urls:
            raise ChainError("не задано ни одного адреса Solana RPC")
        self._urls = urls
        self._mints = {normalize_address(item) for item in (mints or {USDC_MINT, USDT_MINT})}
        self._timeout = timeout
        self._transport = transport
        self._signature_limit = max(1, min(signature_limit, 1000))
        self._max_pages = max(1, max_pages)
        self._overlap = max(0, overlap_slots)
        self._attempts = max(1, attempts)
        self._retry_pause = max(0.0, retry_pause)
        self._preferred = 0
        #: Кэш разобранных транзакций: повторный проход по тому же окну
        #: не должен стоить запросов. Транзакция неизменяема.
        self._transactions: dict[str, dict | None] = {}
        self._cache_limit = 5_000

    def normalize_address(self, address: str) -> str:
        return normalize_address(address)

    async def _call(self, method: str, params: list) -> object:
        """Запрос к Solana RPC с перебором узлов и повтором на сбоях."""
        payload = {"jsonrpc": "2.0", "id": 1, "method": method, "params": params}
        last_error: Exception | None = None

        for attempt in range(self._attempts):
            for offset in range(len(self._urls)):
                index = (self._preferred + offset) % len(self._urls)
                url = self._urls[index]
                try:
                    async with httpx.AsyncClient(
                        timeout=self._timeout, transport=self._transport
                    ) as client:
                        response = await client.post(url, json=payload)
                    if response.status_code >= 500:
                        last_error = ChainError(f"{url} ответил {response.status_code}")
                        continue
                    response.raise_for_status()
                    body = response.json()
                except (httpx.HTTPError, ValueError) as exc:
                    # У сетевых исключений httpx текст бывает пустым, поэтому
                    # подставляется имя класса: иначе разбирать нечего.
                    last_error = ChainError(
                        f"Solana RPC недоступен: {str(exc) or type(exc).__name__}"
                    )
                    continue

                if isinstance(body, dict) and body.get("error"):
                    message = str(body["error"])[:200]
                    # Ошибка метода повтором не лечится — это не сбой сети.
                    raise ChainError(f"Solana RPC вернул ошибку: {message}")
                self._preferred = index
                return body.get("result") if isinstance(body, dict) else None

            if attempt + 1 < self._attempts:
                await asyncio.sleep(self._retry_pause)

        raise last_error or ChainError("Solana RPC недоступен")

    async def latest_block(self) -> int:
        """Номер последнего слота."""
        result = await self._call("getSlot", [{"commitment": "finalized"}])
        if not isinstance(result, int):
            raise ChainError("getSlot не вернул номер слота")
        return result

    async def block_hash(self, block_number: int) -> str | None:
        """Хеша нет: в Solana слоты пропускаются, а финализированные не меняются.

        Пустой ответ конфирмер понимает как «сверять нечего» и не считает это
        реорганизацией — для Solana это верное поведение.
        """
        return None

    async def signatures(
        self, address: str, *, before: str | None = None
    ) -> list[dict]:
        """Подписи транзакций адреса, от свежих к старым."""
        options: dict = {"limit": self._signature_limit}
        if before:
            options["before"] = before
        result = await self._call("getSignaturesForAddress", [address, options])
        if result is None:
            return []
        if not isinstance(result, list):
            raise ChainError("неожиданный ответ getSignaturesForAddress")
        return [entry for entry in result if isinstance(entry, dict)]

    async def transaction(self, signature: str) -> dict | None:
        """Разобранная транзакция по подписи, с кэшем."""
        if signature in self._transactions:
            return self._transactions[signature]
        result = await self._call(
            "getTransaction",
            [
                signature,
                {
                    "encoding": "jsonParsed",
                    "maxSupportedTransactionVersion": self.SUPPORTED_TX_VERSION,
                },
            ],
        )
        parsed = result if isinstance(result, dict) else None
        if len(self._transactions) < self._cache_limit:
            self._transactions[signature] = parsed
        return parsed

    async def balances(
        self,
        addresses: set[str] | frozenset[str],
        tokens: Sequence[tuple[str, str, int]] = (),
    ) -> list[AddressBalance]:
        """Балансы адресов: монета сети и указанные SPL-токены.

        Монета сети показывается всегда, даже когда на счету ноль: без SOL
        адрес не оплатит комиссию. Токен тоже показывается всегда: это актив,
        который мы принимаем в оплату, и ноль на нём — нужная строка.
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
                lamports = await self._call("getBalance", [address])
                # getBalance отвечает объектом `{context, value}`, а не числом.
                # Проверка «целое ли это» без разбора объекта означала бы, что
                # баланс монеты сети ВСЕГДА читается как ноль: настоящий кошелёк
                # с SOL выглядел бы пустым. Найдено комплексной проверкой —
                # до неё ноль здесь молча принимался за правду.
                if isinstance(lamports, dict):
                    lamports = lamports.get("value")
                if not isinstance(lamports, int):
                    # Отсутствие ответа нулём считать нельзя: кошелёк без
                    # монеты и сломанный узел выглядели бы одинаково.
                    raise ChainError(f"getBalance вернул не число: {lamports!r}")
                balances.append(
                    Balance(
                        contract="",
                        amount_raw=lamports,
                        decimals=NATIVE_DECIMALS.get(self.network, 9),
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

    async def _token_balance(self, address: str, mint: str) -> int:
        """Баланс SPL-токена у владельца.

        Спрашиваются именно счета владельца по конкретной монете: у одного
        адреса их бывает несколько (разные токены), и складывать их нельзя.
        Если счетов нет — это ноль, а не ошибка: токен могли не заводить.
        """
        result = await self._call(
            "getTokenAccountsByOwner",
            [address, {"mint": normalize_address(mint)}, {"encoding": "jsonParsed"}],
        )
        if result is None:
            # Не «ноль», а «не прочитано»: иначе отсутствие ответа выглядело бы
            # как отсутствие токена.
            raise ChainError("getTokenAccountsByOwner не вернул результат")
        if not isinstance(result, dict):
            raise ChainError("неожиданный ответ getTokenAccountsByOwner")
        accounts = result.get("value")
        if accounts is None:
            raise ChainError("в ответе нет списка счетов")
        total = 0
        for account in accounts or []:
            amount = (
                ((account.get("account") or {}).get("data") or {})
                .get("parsed", {})
                .get("info", {})
                .get("tokenAmount", {})
                .get("amount")
            )
            if amount is None:
                # Счёт есть, а суммы в нём нет — это неполный ответ, и молча
                # пропустить его значит показать заниженный баланс.
                raise ChainError("в счёте токена нет суммы")
            total += int(amount)
        return total

    async def transfers_in_range(
        self,
        from_block: int,
        to_block: int,
        addresses: set[str] | frozenset[str],
    ) -> RangeResult:
        """Переводы на указанные адреса за диапазон слотов.

        Список подписей у адреса упорядочен от свежих к старым, поэтому
        перебор прекращается, как только слоты уходят ниже окна. Это не
        оптимизация ради скорости: у шумного адреса список длинный, и без
        остановки мы бы вычитывали его целиком на каждом проходе.
        """
        if not addresses:
            return RangeResult(last_block=from_block - 1, complete=True)
        if to_block < from_block:
            return RangeResult(last_block=from_block - 1, complete=True)

        window_start = max(0, from_block - self._overlap)
        events: list[TransferEvent] = []
        seen: set[tuple[str, int]] = set()

        for address in sorted({normalize_address(item) for item in addresses}):
            before: str | None = None
            for _ in range(self._max_pages):
                try:
                    entries = await self.signatures(address, before=before)
                except ChainError as exc:
                    return RangeResult(
                        events=events,
                        last_block=from_block - 1,
                        complete=False,
                        error=str(exc),
                    )
                if not entries:
                    break
                reached_past_window = False
                for entry in entries:
                    slot = entry.get("slot")
                    signature = entry.get("signature")
                    if not isinstance(slot, int) or not signature:
                        continue
                    if slot > to_block:
                        continue
                    if slot < window_start:
                        reached_past_window = True
                        continue
                    if entry.get("err"):
                        continue  # транзакция не состоялась
                    try:
                        parsed = await self.transaction(str(signature))
                    except ChainError as exc:
                        # ОДНА нечитаемая транзакция не должна останавливать
                        # весь проход. Если прервать проход, курсор не сдвинется,
                        # и следующий проход упрётся в ту же транзакцию — матчер
                        # встанет навсегда, перестав находить ЛЮБЫЕ платежи.
                        # Поэтому пропускаем её и говорим об этом громко: потерять
                        # один перевод хуже, чем потерять все.
                        logger.error(
                            "транзакция %s не разобрана и пропущена (%s): "
                            "если это платёж, его придётся привязать вручную",
                            signature,
                            exc,
                        )
                        before = str(signature)
                        continue
                    if parsed is None:
                        continue
                    for event in transfers_from_transaction(
                        parsed, owner=address, mints=self._mints, network=self.network
                    ):
                        if event.block_number < window_start:
                            continue
                        if event.dedup_key in seen:
                            continue
                        seen.add(event.dedup_key)
                        events.append(event)
                    before = str(signature)
                if reached_past_window or len(entries) < self._signature_limit:
                    break

        return RangeResult(events=events, last_block=to_block, complete=True)

    async def native_transfers_in_range(
        self,
        from_block: int,
        to_block: int,
        addresses: set[str] | frozenset[str],
    ) -> list[TransferEvent]:
        """Поступления монеты сети (SOL) на указанные адреса.

        Нужны не для зачисления — платить монетой сети мы не умеем, — а чтобы
        не молчать: плательщик может отправить SOL вместо USDT, и тогда деньги
        ушли на адрес приёма, а сервис не сказал об этом ни строчки.

        Обход списка подписей повторяет `transfers_in_range` намеренно, хотя
        и похож на него. Разница не только в разборе: здесь нужен другой фильтр
        (см. `native_transfers_from_transaction`), а трогать проверенный путь
        токенов ради экономии тридцати строк не стоит — он принимает платежи.

        Стоимость почти нулевая: транзакции берутся из того же кэша по подписи,
        а их уже вычитал путь токенов в этом же проходе.
        """
        if not addresses:
            return []
        if to_block < from_block:
            return []

        window_start = max(0, from_block - self._overlap)
        events: list[TransferEvent] = []
        seen: set[tuple[str, int]] = set()

        for address in sorted({normalize_address(item) for item in addresses}):
            before: str | None = None
            for _ in range(self._max_pages):
                try:
                    entries = await self.signatures(address, before=before)
                except ChainError as exc:
                    # Ошибка чтения здесь не должна прерывать проход: поиск
                    # монет идёт в том же проходе, что и платежи, а без сдвига
                    # курсора матчер перечитывал бы те же слоты и перестал
                    # находить ЛЮБЫЕ платежи.
                    logger.warning(
                        "поиск переводов монеты сети остановлен на адресе %s: %s. "
                        "Платежи токенами это не затрагивает",
                        address,
                        exc,
                    )
                    break
                if not entries:
                    break
                reached_past_window = False
                for entry in entries:
                    slot = entry.get("slot")
                    signature = entry.get("signature")
                    if not isinstance(slot, int) or not signature:
                        continue
                    if slot > to_block:
                        continue
                    if slot < window_start:
                        reached_past_window = True
                        continue
                    if entry.get("err"):
                        continue  # транзакция не состоялась
                    try:
                        parsed = await self.transaction(str(signature))
                    except ChainError as exc:
                        # Как и у платежей токенами: одна нечитаемая транзакция
                        # не должна останавливать поиск монет целиком.
                        logger.warning(
                            "транзакция %s не разобрана при поиске монеты сети (%s)",
                            signature,
                            exc,
                        )
                        before = str(signature)
                        continue
                    if parsed is None:
                        continue
                    for event in native_transfers_from_transaction(
                        parsed, owner=address, network=self.network
                    ):
                        if event.block_number < window_start:
                            continue
                        if event.dedup_key in seen:
                            continue
                        seen.add(event.dedup_key)
                        events.append(event)
                    before = str(signature)
                if reached_past_window or len(entries) < self._signature_limit:
                    break

        return events
