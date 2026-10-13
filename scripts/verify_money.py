"""Проверка денежной логики без сторонних зависимостей.

Запуск: python scripts/verify_money.py
Это дымовой тест для окружения, где ещё не установлен pytest.
"""

from __future__ import annotations

import sys
from decimal import Decimal
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from invora.core.money import (  # noqa: E402
    allocate_unique_amount,
    classify_payment,
    covers_invoice,
    format_raw,
    tail_capacity,
    tail_unit,
    to_raw,
)

failures: list[str] = []


def check(label: str, actual: object, expected: object) -> None:
    if actual != expected:
        failures.append(f"{label}: ожидалось {expected!r}, получено {actual!r}")
    else:
        print(f"  ok  {label} = {actual!r}")


print("— точность и десятичные —")
# USDT TRC20: 6 знаков
check("to_raw(10 USDT, 6)", to_raw(Decimal("10"), 6), 10_000_000)
check("to_raw(10.004271, 6)", to_raw(Decimal("10.004271"), 6), 10_004_271)
# BSC-USD: 18 знаков — здесь ломаются наивные реализации
check("to_raw(10, 18)", to_raw(Decimal("10"), 18), 10 * 10**18)
# округление вниз: нельзя требовать больше точности токена
check("to_raw(10.9999999, 6) вниз", to_raw(Decimal("10.9999999"), 6), 10_999_999)
check("format_raw(10004271, 6)", format_raw(10_004_271, 6), "10.004271")

print("— шаг хвоста —")
check("tail_unit(6)", tail_unit(6), 1)
check("tail_unit(18)", tail_unit(18), 10**12)
check("tail_unit(2)", tail_unit(2), 1)
check("tail_capacity(6)", tail_capacity(6), 9999)
check("tail_capacity(18)", tail_capacity(18), 9999)
check("tail_capacity(0) — хвост невозможен", tail_capacity(0), 0)

print("— подбор уникальной суммы —")
base = to_raw(Decimal("10"), 6)
amount, tail = allocate_unique_amount(base, 6, set(), "invoice-1")
check("хвост в диапазоне", 1 <= tail <= 9999, True)
check("сумма = base + хвост", amount, base + tail)
check("отклонение < 0.01 USDT", amount - base < 10_000, True)

# Занятые суммы не должны переиспользоваться
amount2, tail2 = allocate_unique_amount(base, 6, {amount}, "invoice-1")
check("второй вызов даёт другой хвост", tail2 != tail, True)

# Детерминированность: один и тот же ключ даёт один и тот же старт
a1, t1 = allocate_unique_amount(base, 6, set(), "invoice-42")
a2, t2 = allocate_unique_amount(base, 6, set(), "invoice-42")
check("детерминированность по ключу", (a1, t1), (a2, t2))

# Соседние инвойсы не должны получать хвосты 1, 2, 3 подряд
tails = {allocate_unique_amount(base, 6, set(), f"inv-{i}")[1] for i in range(40)}
check("разброс хвостов (>=30 различных из 40)", len(tails) >= 30, True)

# Для 18-значного токена хвост должен жить в тех же 6 знаках после точки
amount18, tail18 = allocate_unique_amount(to_raw(Decimal("10"), 18), 18, set(), "inv-18")
check("хвост 18-dec сдвинут на 1e12", (amount18 - to_raw(Decimal("10"), 18)) % 10**12, 0)

print("— допуски —")
expected = to_raw(Decimal("10"), 6)
check("недоплата 0.5%% при допуске 1%% зачитывается", covers_invoice(to_raw("9.95", 6), expected, 100), True)
check("недоплата 5%% при допуске 1%% не зачитывается", covers_invoice(to_raw("9.5", 6), expected, 100), False)
check("переплата зачитывается", covers_invoice(to_raw("12", 6), expected, 100), True)
check("classify ровно", classify_payment(expected, expected, 100), "paid")
check("classify переплата", classify_payment(to_raw("11", 6), expected, 100), "overpaid")
check("classify недоплата в допуске", classify_payment(to_raw("9.95", 6), expected, 100), "paid")
check("classify частичная", classify_payment(to_raw("5", 6), expected, 100), "partial")
check("classify ничего", classify_payment(0, expected, 100), "none")

print()
if failures:
    print(f"ПРОВАЛЕНО {len(failures)}:")
    for line in failures:
        print(f"  FAIL {line}")
    sys.exit(1)
print("Все проверки денежной логики пройдены.")
