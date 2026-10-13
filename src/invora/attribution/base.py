"""Стратегии атрибуции платежа.

Задача стратегии — ответить на единственный вопрос: «куда платить и сколько,
чтобы этот платёж можно было отнести именно к этому инвойсу».

Стратегия намеренно синхронная и не знает про БД: доступ к занятым суммам
делает сервисный слой. Так ядро подбора остаётся чистым и тестируемым.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

from invora.db.models import WalletMode


class AttributionError(Exception):
    """Не удалось выделить платёжную реквизиту под инвойс."""


@dataclass(frozen=True, slots=True)
class Allocation:
    """Что показать плательщику."""

    address: str
    amount_raw: int
    amount_base_raw: int
    tail: int
    mode: WalletMode


class AttributionStrategy(Protocol):
    mode: WalletMode

    def allocate(
        self,
        *,
        wallet_address: str,
        base_raw: int,
        decimals: int,
        taken_raw: set[int] | frozenset[int],
        key: str,
    ) -> Allocation:
        """Выделить адрес и уникальную сумму."""
        ...

    def release(self, *, amount_raw: int, tail: int) -> None:
        """Освободить хвост после истечения или отмены инвойса."""
        ...
