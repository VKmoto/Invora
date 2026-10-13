"""Проверка адаптера Tron против настоящей цепи.

До этого адаптер был проверен только на синтетических логах: разбор `Transfer`,
нормализация адресов и чтение блоков ни разу не встречались с настоящим
TronGrid. Скрипт закрывает именно этот разрыв и попутно отвечает на вопрос
«доступен ли RPC из этой точки» — а он стоит в списке рисков деплоя.

Что проверяется:
  1. доступность каждого RPC и задержка ответа;
  2. вершина цепи и совпадение хеша блока с тем, что вернул узел
     (этим пользуется конфирмер при поиске реоргов);
  3. чтение последних блоков и разбор TRC20-логов на настоящих данных;
  4. что канонический контракт USDT опознаётся и его переводы декодируются;
  5. скорость чтения — сколько блоков в секунду получается реально.

Запуск:
    python scripts/verify_tron.py                       # сеть из настроек
    python scripts/verify_tron.py --rpc https://api.trongrid.io --network mainnet
    python scripts/verify_tron.py --blocks 10

Скрипт только читает. Ключи и приватные данные не требуются.
"""

from __future__ import annotations

import argparse
import asyncio
import sys
import time
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from invora.chains.base import ChainError  # noqa: E402
from invora.chains.tron import TronClient  # noqa: E402
from invora.core.money import format_raw  # noqa: E402


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Проверить адаптер Tron на живой цепи")
    parser.add_argument("--rpc", default=None, help="RPC. Без него берётся из настроек")
    parser.add_argument(
        "--network",
        default=None,
        choices=["mainnet", "nile"],
        help="логическая сеть для выбора контракта",
    )
    parser.add_argument("--blocks", type=int, default=15, help="сколько блоков прочитать")
    parser.add_argument("--examples", type=int, default=3, help="сколько переводов показать")
    return parser.parse_args()


def resolve(args: argparse.Namespace):
    """Собрать клиент и ожидаемый актив из настроек или аргументов."""
    from invora.core.assets import UnknownAsset, get_asset
    from invora.core.config import get_settings

    settings = get_settings()
    network = args.network or settings.tron_network
    rpc_urls = [args.rpc] if args.rpc else settings.tron_rpc_urls

    # Настройки читают сеть из окружения, поэтому для проверки mainnet
    # подменяем переменную: реестр активов опирается именно на неё.
    import os

    previous = os.environ.get("INVORA_TRON_NETWORK")
    os.environ["INVORA_TRON_NETWORK"] = network
    get_settings.cache_clear()
    try:
        asset = get_asset("tron", "USDT")
    except UnknownAsset as exc:
        asset = None
        print(f"актив USDT не определён: {exc}")
    finally:
        if previous is None:
            os.environ.pop("INVORA_TRON_NETWORK", None)
        else:
            os.environ["INVORA_TRON_NETWORK"] = previous
        get_settings.cache_clear()

    client = TronClient(
        rpc_urls,
        api_key=settings.trongrid_api_key,
        timeout=20.0,
    )
    return client, asset, network, rpc_urls


async def check_reachability(client: TronClient, rpc_urls: list[str]) -> bool:
    print("[1/5] доступность RPC")
    ok = True
    for url in rpc_urls:
        started = time.perf_counter()
        try:
            # Обращаемся напрямую, чтобы измерить именно этот адрес,
            # а не тот, который выбрал failover.
            import httpx

            async with httpx.AsyncClient(timeout=20.0) as http:
                response = await http.post(f"{url.rstrip('/')}/wallet/getnowblock", json={})
                response.raise_for_status()
            elapsed = (time.perf_counter() - started) * 1000
            print(f"  {url}: OK, {elapsed:.0f} мс")
        except Exception as exc:  # noqa: BLE001
            ok = False
            print(f"  {url}: НЕДОСТУПЕН — {type(exc).__name__}: {str(exc)[:200]}")
    return ok


async def check_head(client: TronClient) -> int | None:
    print("\n[2/5] вершина цепи и хеш блока")
    try:
        latest = await client.latest_block()
    except ChainError as exc:
        print(f"  не удалось получить вершину: {exc}")
        return None
    print(f"  вершина: {latest}")

    stored = await client.block_hash(latest)
    if stored is None:
        print("  хеш блока не получен — конфирмер не сможет искать реорги")
        return latest
    # Повторный запрос должен вернуть тот же хеш: иначе реорг-детект
    # срабатывал бы на каждом проходе.
    again = await client.block_hash(latest)
    print(f"  хеш блока: {stored[:16]}…, повтор совпадает: {stored == again}")
    return latest


async def scan_blocks(client: TronClient, latest: int, count: int):
    print(f"\n[3/5] чтение последних {count} блоков")
    first = max(1, latest - count + 1)
    events = []
    failures = 0
    started = time.perf_counter()
    for number in range(first, latest + 1):
        try:
            events.extend(await client.transfers_in_block(number))
        except ChainError as exc:
            failures += 1
            print(f"  блок {number}: ошибка — {str(exc)[:120]}")
    elapsed = time.perf_counter() - started
    blocks = latest - first + 1
    print(f"  прочитано блоков: {blocks - failures} из {blocks}, ошибок: {failures}")
    print(f"  время: {elapsed:.1f} с ({blocks / elapsed:.1f} блоков/с)")
    print(f"  TRC20-переводов разобрано: {len(events)}")
    return events, failures


def check_decoding(events, asset, examples: int) -> bool:
    print("\n[4/5] разбор логов")
    if not events:
        print("  переводов не найдено — проверить нечего")
        return False

    contracts = Counter(event.contract for event in events)
    print(f"  различных контрактов: {len(contracts)}")
    for contract, amount in contracts.most_common(5):
        print(f"    {contract}: {amount} переводов")

    if asset is None:
        print("  ожидаемый контракт USDT не задан — сравнение пропущено")
        return True

    matching = [event for event in events if event.contract == asset.contract]
    print(f"  переводов {asset.key} ({asset.contract}): {len(matching)}")
    if not matching:
        print("  ВНИМАНИЕ: переводов ожидаемого токена в этих блоках не нашлось")
        return False

    for event in matching[:examples]:
        print(
            f"    {format_raw(event.amount_raw, asset.decimals)} {asset.symbol}"
            f"  от {event.from_address[:12]}…"
            f"  на {event.to_address[:12]}…"
            f"  блок {event.block_number}"
        )
        print(f"      tx {event.tx_hash}")

    # Проверки здравости: их отсутствие означало бы, что декодер что-то путает.
    print("\n  проверки здравости:")
    all_positive = all(event.amount_raw > 0 for event in events)
    print(f"    все суммы положительны: {all_positive}")
    addresses_ok = all(
        event.to_address.startswith("T") and len(event.to_address) == 34
        for event in events
    )
    print(f"    все адреса в base58: {addresses_ok}")
    unique_keys = {event.dedup_key for event in events}
    print(f"    ключи (tx, log_index) уникальны: {len(unique_keys) == len(events)}")
    ordered = all(
        events[index].block_number <= events[index + 1].block_number
        for index in range(len(events) - 1)
    )
    print(f"    блоки идут по возрастанию: {ordered}")
    return all_positive and addresses_ok and ordered


async def check_failover(client: TronClient) -> None:
    print("\n[5/5] перебор провайдеров")
    print(f"  провайдеров в клиенте: {len(client._urls)}")  # noqa: SLF001
    print("  failover проверяется только при недоступности первого адреса")


async def main() -> int:
    args = parse_args()
    client, asset, network, rpc_urls = resolve(args)

    print(f"сеть: {network}")
    print(f"RPC: {', '.join(rpc_urls)}")
    print(f"ожидаемый актив: {asset.key + ' ' + asset.contract if asset else 'не задан'}\n")

    reachable = await check_reachability(client, rpc_urls)
    if not reachable:
        print("\nИТОГ: RPC недоступен. Для Amvera это значит, что нужен другой провайдер.")
        return 1

    latest = await check_head(client)
    if latest is None:
        print("\nИТОГ: вершину цепи получить не удалось")
        return 1

    events, failures = await scan_blocks(client, latest, args.blocks)
    decoded = check_decoding(events, asset, args.examples)
    await check_failover(client)

    print()
    if failures:
        print(f"ИТОГ: адаптер работает, но {failures} блоков не прочитаны")
        return 1
    if not decoded:
        print("ИТОГ: логи не подтверждены — нужно разобраться")
        return 1
    print("ИТОГ: адаптер читает настоящую цепь и корректно разбирает переводы")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
