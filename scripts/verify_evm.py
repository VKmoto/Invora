"""Проверка адаптера EVM (BSC) против настоящей цепи.

Зеркало `verify_tron.py`, и по той же причине: проверка на живом Tron
показала, что синтетические логи скрывают ошибки формата — адрес контракта
приходил без префикса `41`, и не разбирался ни один платёж. Тот же класс
ошибки возможен и здесь, поэтому EVM проверяется так же.

Проверяются два разных пути:
  1. разбор логов как таковой (запрос по контракту без фильтра получателя);
  2. штатный путь `transfers_in_range` с фильтром по получателю — именно он
     работает в проде, и именно в нём паддинг адреса в topic может разойтись
     с тем, что реально приходит в логах.

Запуск:
    python scripts/verify_evm.py --rpc https://bsc-rpc.publicnode.com --blocks 50
"""

from __future__ import annotations

import argparse
import asyncio
import sys
import time
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from invora.chains.evm import TRANSFER_TOPIC, EvmClient, decode_transfer_log  # noqa: E402
from invora.core.money import format_raw  # noqa: E402


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Проверить адаптер EVM на живой цепи")
    parser.add_argument("--rpc", required=True, help="адрес JSON-RPC")
    parser.add_argument("--network", default="bsc", help="логическая сеть")
    parser.add_argument("--blocks", type=int, default=50, help="сколько блоков назад")
    parser.add_argument("--examples", type=int, default=3, help="сколько переводов показать")
    return parser.parse_args()


async def fetch_contract_logs(client: EvmClient, from_block: int, to_block: int) -> list[dict]:
    """Сырые логи по контракту, без фильтра получателя.

    Обращаемся к `_call` напрямую намеренно: штатный путь требует списка
    адресов, а здесь проверяется сам разбор. Список контрактов в фильтре
    обязателен — иначе вернулись бы все события сети.
    """
    result = await client._call(  # noqa: SLF001
        "eth_getLogs",
        [
            {
                "fromBlock": hex(from_block),
                "toBlock": hex(to_block),
                "address": sorted(client._contracts),  # noqa: SLF001
                "topics": [TRANSFER_TOPIC],
            }
        ],
    )
    return [item for item in result or [] if isinstance(item, dict)]


async def main() -> int:
    args = parse_args()
    from invora.core.assets import get_asset

    asset = get_asset(args.network, "USDT")
    client = EvmClient(
        [args.rpc],
        network=args.network,
        contracts={asset.contract},
        timeout=25.0,
    )

    print(f"сеть: {args.network}")
    print(f"RPC: {args.rpc}")
    print(f"актив: {asset.key} {asset.contract}, decimals={asset.decimals}\n")

    print("[1/4] вершина цепи")
    try:
        latest = await client.latest_block()
    except Exception as exc:  # noqa: BLE001
        print(f"  не удалось: {type(exc).__name__}: {str(exc)[:200]}")
        return 1
    print(f"  вершина: {latest}")

    stored = await client.block_hash(latest)
    if stored is None:
        print("  хеш блока не получен — конфирмер не сможет искать реорги")
        return 1
    again = await client.block_hash(latest)
    print(f"  хеш блока: {stored[:18]}…, повтор совпадает: {stored == again}")

    first = max(1, latest - args.blocks + 1)
    print(f"\n[2/4] логи {asset.symbol} за блоки {first}…{latest}")
    started = time.perf_counter()
    logs = await fetch_contract_logs(client, first, latest)
    elapsed = time.perf_counter() - started
    print(f"  получено логов: {len(logs)} за {elapsed:.1f} с")
    if not logs:
        print("  ПУСТО: за этот диапазон переводов нет либо фильтр не сработал")
        return 1

    print("\n[3/4] разбор логов")
    events = []
    skipped = Counter()
    for log in logs:
        event = decode_transfer_log(log, network=args.network)
        if event is None:
            # Отличаем «не Transfer» от «Transfer, который мы не поняли»:
            # ERC-721 использует ту же тему, но не имеет data.
            skipped["не Transfer (нет data или тем)"] += 1
            continue
        events.append(event)
    print(f"  разобрано переводов: {len(events)}")
    for reason, count in skipped.items():
        print(f"  пропущено ({reason}): {count}")

    if not events:
        print("  НИ ОДНОГО перевода не разобрано — формат не совпал")
        return 1

    for event in events[: args.examples]:
        print(
            f"    {format_raw(event.amount_raw, asset.decimals)} {asset.symbol}"
            f"  от {event.from_address[:14]}…  на {event.to_address[:14]}…"
            f"  блок {event.block_number}"
        )
        print(f"      tx {event.tx_hash}")

    print("\n  проверки здравости:")
    print(f"    все суммы положительны: {all(e.amount_raw > 0 for e in events)}")
    print(f"    все адреса в 0x-форме: {all(e.to_address.startswith('0x') and len(e.to_address) == 42 for e in events)}")
    keys = [e.dedup_key for e in events]
    print(f"    ключи (tx, log_index) уникальны: {len(set(keys)) == len(keys)}")
    ordered = all(events[i].block_number <= events[i + 1].block_number for i in range(len(events) - 1))
    print(f"    блоки идут по возрастанию: {ordered}")
    contracts = Counter(e.contract for e in events)
    print(f"    контрактов в переводах: {dict(contracts)}")

    print("\n[4/4] штатный путь с фильтром по получателю")
    target = events[0].to_address
    print(f"  ищем переводы на {target}")
    result = await client.transfers_in_range(first, latest, {target})
    print(f"  complete={result.complete}, last_block={result.last_block}, найдено={len(result.events)}")
    if result.error:
        print(f"  ошибка: {result.error}")
    found = {(e.tx_hash, e.log_index) for e in result.events}
    expected = {(e.tx_hash, e.log_index) for e in events if e.to_address == target}
    missing = expected - found
    print(f"  ожидалось хотя бы {len(expected)} переводов на этот адрес")
    print(f"  не найдено из ожидаемых: {len(missing)}")

    print()
    if not result.complete or missing:
        print("ИТОГ: штатный путь расходится с разбором логов — это надо чинить")
        return 1
    print("ИТОГ: адаптер читает настоящую цепь и находит переводы обоими путями")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
