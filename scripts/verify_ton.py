"""Проверка адаптера TON против настоящей сети.

Зеркало `verify_tron.py` и `verify_evm.py`, и по той же причине: синтетические
данные не знают реального формата. В TON это особенно важно, потому что
проверять приходится сразу три вещи, которых нет в других сетях: две формы
адреса, комментарий к переводу и «время вместо высоты блока».

Что делает:
  1. проверяет преобразование адресов в обе стороны на настоящем контракте USDT;
  2. читает время последнего мастерчейн-блока;
  3. берёт с цепи настоящий адрес, получавший USDT, и просит адаптер найти
     переводы за интервал;
  4. показывает расшифрованные переводы и проверки здравости.

Запуск:
    python scripts/verify_ton.py
    python scripts/verify_ton.py --address EQ... --minutes 30
"""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from invora.chains.ton import (  # noqa: E402
    TON_USDT_MASTER,
    TonClient,
    normalize_address,
    to_friendly,
)
from invora.core.money import Asset, format_raw  # noqa: E402


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Проверить адаптер TON на живой сети")
    parser.add_argument("--address", default=None, help="адрес для проверки (friendly или raw)")
    parser.add_argument("--minutes", type=int, default=30, help="за сколько минут искать переводы")
    parser.add_argument("--examples", type=int, default=3, help="сколько переводов показать")
    return parser.parse_args()


async def find_active_address(client: TonClient) -> str | None:
    """Взять с цепи адрес, который недавно получал USDT."""
    data = await client._get(  # noqa: SLF001
        "/jetton/transfers", {"jetton_master": TON_USDT_MASTER, "limit": 5}
    )
    rows = (data or {}).get("jetton_transfers") or [] if isinstance(data, dict) else []
    for row in rows:
        destination = row.get("destination")
        if destination:
            try:
                return normalize_address(str(destination))
            except Exception:  # noqa: BLE001
                continue
    return None


def ok(condition: bool, message: str) -> bool:
    print(f"    {'OK  ' if condition else 'ПРОВАЛ'}  {message}")
    return condition


async def main() -> int:
    args = parse_args()
    usdt = Asset(network="ton", symbol="USDT", contract=TON_USDT_MASTER, decimals=6)
    client = TonClient()
    failures = 0

    print("[1/4] преобразование адресов")
    friendly = to_friendly(TON_USDT_MASTER)
    print(f"    raw -> friendly: {friendly}")
    print(f"    friendly -> raw: {normalize_address(friendly)}")
    failures += not ok(
        normalize_address(friendly) == TON_USDT_MASTER, "friendly разбирается в исходный raw"
    )
    failures += not ok(to_friendly(TON_USDT_MASTER) == friendly, "сборка friendly устойчива")
    failures += not ok(
        normalize_address(TON_USDT_MASTER.upper().replace("0:", "0:")) == TON_USDT_MASTER,
        "регистр hex не влияет на канон",
    )
    try:
        broken = friendly[:-1] + ("A" if friendly[-1] != "A" else "B")
        normalize_address(broken)
        print("    ПРОВАЛ  испорченный адрес принят (контрольная сумма не проверяется)")
        failures += 1
    except Exception:  # noqa: BLE001
        print("    OK    испорченный адрес отвергнут по контрольной сумме")

    print("\n[2/4] время последнего мастерчейн-блока")
    stamp = await client.latest_block()
    age = int(time.time()) - stamp
    print(f"    {stamp} ({age} с назад)")
    failures += not ok(age < 300, "время свежее")

    print("\n[3/4] поиск настоящих переводов")
    address = args.address or await find_active_address(client)
    if not address:
        print("    не удалось найти адрес с переводами USDT")
        return 1
    if args.address:
        address = normalize_address(address)
    print(f"    адрес: {address}")
    print(f"    friendly: {to_friendly(address)}")

    to_utime = stamp
    from_utime = to_utime - args.minutes * 60
    started = time.perf_counter()
    result = await client.transfers_in_range(from_utime, to_utime, {address})
    elapsed = time.perf_counter() - started
    print(
        f"    интервал [{from_utime}..{to_utime}], за {elapsed:.1f} с: "
        f"переводов={len(result.events)} complete={result.complete}"
    )
    if result.error:
        print(f"    ошибка: {result.error}")
    if not result.events:
        print("    за этот интервал переводов нет — увеличьте --minutes")
        return 1

    print("\n[4/4] разбор переводов")
    for event in result.events[: args.examples]:
        print(
            f"    {format_raw(event.amount_raw, usdt.decimals)} USDT"
            f"  от {to_friendly(event.from_address)[:12]}…"
            f"  блок-время {event.block_number}"
        )
        print(f"      контракт {to_friendly(event.contract)}")
        print(f"      tx {event.tx_hash}")
        if event.comment:
            print(f"      КОММЕНТАРИЙ: {event.comment[:80]!r}")

    print("\n    проверки здравости:")
    failures += not ok(all(e.amount_raw > 0 for e in result.events), "суммы положительны")
    failures += not ok(
        all(e.to_address == address for e in result.events), "все переводы на наш адрес"
    )
    failures += not ok(
        all(e.contract == TON_USDT_MASTER for e in result.events), "все переводы в USDT"
    )
    keys = [e.dedup_key for e in result.events]
    failures += not ok(len(set(keys)) == len(keys), "ключи уникальны")
    failures += not ok(
        all(e.block_number >= from_utime for e in result.events), "время в интервале"
    )

    print()
    if failures:
        print(f"ИТОГ: провалов {failures}")
        return 1
    print("ИТОГ: адаптер TON читает настоящую сеть и корректно разбирает переводы")
    return 0


if __name__ == "__main__":
    import asyncio

    raise SystemExit(asyncio.run(main()))
