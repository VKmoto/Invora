"""Общие примитивы для всех сетей.

Единица обмена между адаптерами сетей и матчером — `TransferEvent`.
Адаптер сети отвечает за две вещи: привести адреса к канону и отдать
нормализованные входящие переводы. Всё остальное сеть не знает.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol


class ChainError(Exception):
    """Ошибка взаимодействия с сетью."""


class UnsupportedAddress(ChainError):
    """Адрес не удалось привести к канонической форме."""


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

    @property
    def dedup_key(self) -> tuple[str, int]:
        """Ключ идемпотентности: уникальный индекс в БД строится по этой паре.

        Одна транзакция может содержать несколько Transfer-логов, поэтому
        одного tx_hash недостаточно.
        """
        return (self.tx_hash, self.log_index)


class ChainAdapter(Protocol):
    """Контракт адаптера сети."""

    network: str

    def normalize_address(self, address: str) -> str:
        """Привести адрес к канонической форме. Бросает UnsupportedAddress."""
        ...

    async def latest_block(self) -> int: ...

    async def fetch_transfers(self, from_block: int, to_block: int) -> list[TransferEvent]:
        """Переводы в диапазоне блоков. Диапазон, а не адрес — см. §8 архитектуры."""
        ...
