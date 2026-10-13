"""Денежные величины и уникальные суммы.

Правила, от которых не отступаем:
  * любая сумма хранится как int в младшей единице токена (raw);
  * float не используется нигде и никогда;
  * конвертация из Decimal в raw округляет ВНИЗ, чтобы мы никогда не требовали
    от плательщика больше, чем позволяет точность токена.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from decimal import ROUND_DOWN, Decimal, getcontext

getcontext().prec = 60

# Хвост уникальной суммы занимает до 6 знаков после точки.
# Для USDT TRC20 (6 decimals) это ровно младшие разряды: 0.000001 .. 0.009999
# Для BSC-USD (18 decimals) хвост сдвигается: 1e12 raw = 0.000001 токена
TAIL_PRECISION = 6
TAIL_MAX = 9999
TAIL_MIN = 1


class MoneyError(ValueError):
    """Некорректная денежная величина."""


@dataclass(frozen=True, slots=True)
class Asset:
    """Описание актива в конкретной сети."""

    network: str
    symbol: str
    contract: str
    decimals: int

    def __post_init__(self) -> None:
        if self.decimals < 0:
            raise MoneyError(f"decimals не может быть отрицательным: {self.decimals}")

    @property
    def key(self) -> str:
        return f"{self.network}:{self.symbol}"


def to_raw(amount: Decimal | int | str, decimals: int) -> int:
    """Перевести человекочитаемую сумму в младшие единицы, округляя вниз."""
    if decimals < 0:
        raise MoneyError(f"decimals не может быть отрицательным: {decimals}")
    value = amount if isinstance(amount, Decimal) else Decimal(str(amount))
    if value < 0:
        raise MoneyError(f"сумма не может быть отрицательной: {value}")
    scaled = value * (Decimal(10) ** decimals)
    return int(scaled.quantize(Decimal(1), rounding=ROUND_DOWN))


def from_raw(raw: int, decimals: int) -> Decimal:
    """Перевести младшие единицы в человекочитаемую сумму."""
    if raw < 0:
        raise MoneyError(f"raw не может быть отрицательным: {raw}")
    return Decimal(raw) / (Decimal(10) ** decimals)


def format_raw(raw: int, decimals: int) -> str:
    """Строковое представление с фиксированной точностью — для счёта плательщику."""
    return f"{from_raw(raw, decimals):.{decimals}f}"


def tail_unit(decimals: int) -> int:
    """Шаг хвоста в младших единицах.

    Для токена с точностью >= 6 знаков хвост живёт в 6-м знаке после точки,
    поэтому шаг больше единицы: у BSC-USD (18 decimals) шаг равен 1e12.
    """
    return 10 ** max(0, decimals - TAIL_PRECISION)


def tail_capacity(decimals: int) -> int:
    """Сколько различимых хвостов помещается в точности токена.

    Возвращает 0, если токен слишком грубый (например decimals=0) — тогда
    уникальная сумма невозможна и нужен режим HD-деривации.
    """
    unit = tail_unit(decimals)
    total_units = (10**decimals) // unit
    return max(0, min(TAIL_MAX, total_units - 1))


def tail_candidates(key: str, decimals: int) -> list[int]:
    """Хвосты в порядке перебора: детерминированный старт + линейное пробирование.

    Детерминированность по ключу инвойса даёт разброс (соседние инвойсы не
    получают хвосты 1, 2, 3 — иначе плательщики путаются), а полный обход
    диапазона гарантирует, что мы найдём свободный хвост, если он есть.
    """
    capacity = tail_capacity(decimals)
    if capacity <= 0:
        return []
    digest = hashlib.sha256(key.encode("utf-8")).digest()
    start = int.from_bytes(digest[:8], "big") % capacity
    return [TAIL_MIN + (start + i) % capacity for i in range(capacity)]


def allocate_unique_amount(
    base_raw: int,
    decimals: int,
    taken_raw: set[int] | frozenset[int],
    key: str,
) -> tuple[int, int]:
    """Подобрать уникальную сумму: base + свободный хвост.

    Возвращает (amount_raw, tail). Бросает MoneyError, если свободных хвостов нет
    либо точность токена не позволяет хвост вообще.
    """
    if base_raw <= 0:
        raise MoneyError(f"базовая сумма должна быть положительной: {base_raw}")
    candidates = tail_candidates(key, decimals)
    if not candidates:
        raise MoneyError(
            f"asset с decimals={decimals} не поддерживает уникальные суммы, "
            "нужен режим HD-деривации"
        )
    unit = tail_unit(decimals)
    for tail in candidates:
        amount = base_raw + tail * unit
        if amount not in taken_raw:
            return amount, tail
    raise MoneyError(
        f"свободных хвостов нет: занято {len(taken_raw)} из {len(candidates)}"
    )


def tolerance_floor(expected_raw: int, bps: int) -> int:
    """Нижняя граница допустимой недоплаты."""
    if bps < 0:
        raise MoneyError(f"tolerance_bps не может быть отрицательным: {bps}")
    if bps > 10_000:
        raise MoneyError(f"tolerance_bps не может превышать 10000: {bps}")
    return expected_raw - (expected_raw * bps) // 10_000


def covers_invoice(received_raw: int, expected_raw: int, bps: int) -> bool:
    """Считается ли полученная сумма достаточной для оплаты инвойса.

    Переплата закрывает инвойс всегда. Недоплата — только в пределах допуска.
    """
    return received_raw >= tolerance_floor(expected_raw, bps)


def classify_payment(
    received_raw: int, expected_raw: int, bps: int
) -> str:
    """Отнести платёж к категории: paid | overpaid | partial.

    Используется матчером, чтобы не размазывать эту логику по воркерам.
    """
    if received_raw <= 0:
        return "none"
    if received_raw >= expected_raw:
        return "paid" if received_raw == expected_raw else "overpaid"
    if covers_invoice(received_raw, expected_raw, bps):
        return "paid"
    return "partial"
