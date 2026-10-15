"""Общие примитивы для всех сетей.

Единица обмена между адаптерами сетей и матчером — `TransferEvent`.
Адаптер сети отвечает за две вещи: привести адреса к канону и отдать
нормализованные входящие переводы. Всё остальное сеть не знает.

`RangeResult` существует ради одного свойства: матчер обязан знать, до какого
блока он **реально** дочитал. Если адаптер вернул бы просто список переводов,
то при сбое посередине диапазона курсор сдвинулся бы дальше прочитанного,
и платежи из пропущенных блоков исчезли бы навсегда.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Protocol


class ChainError(Exception):
    """Ошибка взаимодействия с сетью."""


class UnsupportedAddress(ChainError):
    """Адрес не удалось привести к канонической форме."""


#: Признак нативного перевода (монеты сети) вместо перевода токена.
#:
#: Лежит в поле `contract`, потому что поле обязательное, а у нативного перевода
#: контракта нет. В реестре активов такого контракта нет и быть не должно:
#: нативными монетами платить нельзя. Но замечать такие переводы нужно —
#: иначе об ошибке плательщика не узнаёт никто (см. `native_transfers_in_range`
#: в адаптерах).
NATIVE_CONTRACT = "native"

#: Индекс нативного перевода в ключе идемпотентности там, где в одной
#: транзакции может быть много настоящих логов (EVM и Solana).
#:
#: Отрицательный намеренно: настоящие индексы логов начинаются с нуля, поэтому
#: минус единица не совпадёт с переводом токена из той же транзакции. У Tron
#: и TON нативный перевод приходит отдельной транзакцией, там годится ноль —
#: он уже используется в работающем коде, и менять его без нужды не стоит.
NATIVE_LOG_INDEX = -1


@dataclass(frozen=True, slots=True)
class TransferEvent:
    """Нормализованный входящий перевод токена."""

    network: str
    contract: str
    from_address: str
    to_address: str
    amount_raw: int
    tx_hash: str
    log_index: int
    block_number: int
    block_hash: str | None = None
    #: Текстовый комментарий к переводу, если сеть его несёт.
    #:
    #: В TON комментарий прикладывается к переводу jetton и доезжает до
    #: получателя — это родной для сети способ связать платёж с заказом,
    #: надёжнее подбора суммы. В Tron и EVM комментария у перевода токена
    #: нет, поэтому там поле остаётся пустым.
    comment: str | None = None

    @property
    def dedup_key(self) -> tuple[str, int]:
        """Ключ идемпотентности: уникальный индекс в БД строится по этой паре.

        Одна транзакция может содержать несколько Transfer-логов, поэтому
        одного tx_hash недостаточно.
        """
        return (self.tx_hash, self.log_index)


@dataclass(frozen=True, slots=True)
class RangeResult:
    """Результат чтения диапазона блоков."""

    events: list[TransferEvent] = field(default_factory=list)
    #: Последний блок, который адаптер действительно прочитал.
    #: При пустом диапазоне или отсутствии адресов остаётся `from_block - 1`:
    #: курсор не должен двигаться за то, что не прочитано.
    last_block: int = 0
    #: Прочитан ли диапазон целиком.
    complete: bool = True
    error: str | None = None


class BlockReader(Protocol):
    """Минимум, нужный конфирмеру: вершина цепи и хеш конкретной высоты.

    Отдельный протокол, потому что подтверждения и реорги устроены одинаково
    во всех поддерживаемых сетях, а чтение переводов — по-разному.
    """

    async def latest_block(self) -> int: ...

    async def block_hash(self, block_number: int) -> str | None: ...


class BalanceReader(Protocol):
    """Минимум, нужный экрану «наши адреса»: сколько на них лежит.

    Отдельный протокол, а не часть `ChainAdapter`. Причина: умение читать
    переводы нужно воркерам всегда, а баланс — только пульту владельца.
    Требовать его от каждого адаптера значило бы ломать сборку там, где
    баланс не нужен вовсе.
    """

    async def balances(
        self,
        addresses: set[str] | frozenset[str],
        tokens: Sequence[tuple[str, str, int]] = (),
    ) -> list["AddressBalance"]: ...


@dataclass(frozen=True, slots=True)
class Balance:
    """Сколько одного актива лежит на адресе, в младших единицах."""

    #: Контракт токена. Пустая строка означает монету сети.
    contract: str
    amount_raw: int
    decimals: int
    symbol: str


@dataclass(frozen=True, slots=True)
class AddressBalance:
    """Балансы одного адреса.

    Ошибка лежит рядом с данными, а не вместо них: если монету сети прочитать
    удалось, а токен — нет, владелец должен увидеть и число, и причину.
    Молча показать ноль вместо «не смог прочитать» — худшее из возможного:
    пустой адрес и сломанный провайдер выглядели бы одинаково.
    """

    network: str
    address: str
    balances: list[Balance] = field(default_factory=list)
    error: str | None = None


class ChainAdapter(BlockReader, Protocol):
    """Контракт адаптера сети."""

    network: str

    def normalize_address(self, address: str) -> str:
        """Привести адрес к канонической форме. Бросает UnsupportedAddress."""
        ...

    async def latest_block(self) -> int: ...

    async def block_hash(self, block_number: int) -> str | None: ...

    async def transfers_in_range(
        self,
        from_block: int,
        to_block: int,
        addresses: set[str] | frozenset[str],
    ) -> RangeResult:
        """Переводы в диапазоне блоков, только на указанные адреса.

        Пустое множество адресов означает «искать нечего»: адаптер не делает
        запросов и не двигает курсор. Это безопасное поведение по умолчанию —
        пропустить блок хуже, чем задержаться.
        """
        ...
