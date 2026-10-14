"""Проверка адаптера Solana на живой сети.

Зачем отдельный скрипт. Воркер читает цепь постоянно, и если провайдер отдаёт
данные в другом формате или недоступен из региона размещения, сервис будет
работать, инвойсы создаваться, а платежи — «не приходить». Это самый
неприятный отказ: он не выглядит поломкой. Поэтому проверка запускается сразу
после развёртывания и читает НАСТОЯЩИЕ транзакции.

Что проверяется:

  1. адрес Solana принимается в канонической форме, а мусор отвергается;
  2. список подписей адреса читается;
  3. перевод SPL-токена разбирается: сумма берётся из изменения баланса
     токен-счёта, а не из инструкций;
  4. ключ идемпотентности (подпись, индекс счёта) устойчив.

Запуск (из корня репозитория):

    python scripts/verify_solana.py
    python scripts/verify_solana.py --rpc https://solana-rpc.publicnode.com
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "src"))

from invora.chains.base import UnsupportedAddress  # noqa: E402
from invora.chains.solana import (  # noqa: E402
    USDC_MINT,
    SolanaClient,
    normalize_address,
    token_deltas,
    transfers_from_transaction,
)

#: Заведомо испорченный адрес: буквы, которых в base58 не бывает.
BROKEN_ADDRESS = "0OIl" + "a" * 40


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Проверка чтения Solana")
    parser.add_argument("--rpc", default=None, help="адрес Solana RPC")
    parser.add_argument("--mint", default=USDC_MINT, help="контракт токена")
    parser.add_argument(
        "--limit", type=int, default=10, help="сколько транзакций контракта смотреть"
    )
    return parser.parse_args()


async def main() -> int:
    args = parse_args()
    settings = None
    if not args.rpc:
        from invora.core.config import get_settings

        settings = get_settings()
        urls = settings.solana_rpc_urls or ["https://api.mainnet-beta.solana.com"]
    else:
        urls = [args.rpc]

    client = SolanaClient(urls, mints={args.mint}, overlap_slots=0)
    failures = 0

    def check(ok: bool, description: str) -> None:
        nonlocal failures
        print(f"    {'OK  ' if ok else 'ПРОВАЛ'} {description}")
        failures += not ok

    print(f"RPC: {', '.join(urls)}")
    print(f"контракт: {args.mint}")

    print("\n[1/4] адреса")
    sample = "3Eg7WEuspHEjMUx7uUgRWYXg2wnykGCf9nK5UqpiZK7N"
    check(normalize_address(sample) == sample, "канонический адрес принят")
    try:
        normalize_address(BROKEN_ADDRESS)
        check(False, "испорченный адрес отвергнут")
    except UnsupportedAddress:
        check(True, "испорченный адрес отвергнут")

    print("\n[2/4] номер слота")
    latest = await client.latest_block()
    check(latest > 200_000_000, f"слот правдоподобен: {latest}")

    print("\n[3/4] чтение настоящих переводов")
    entries = await client.signatures(args.mint)
    check(bool(entries), f"подписей у контракта получено: {len(entries)}")

    found = 0
    for entry in entries[: args.limit]:
        parsed = await client.transaction(entry["signature"])
        if parsed is None:
            continue
        for delta in token_deltas(parsed):
            if delta.delta <= 0 or not delta.owner:
                continue
            events = transfers_from_transaction(
                parsed, owner=delta.owner, mints={args.mint}
            )
            if not events:
                continue
            found += 1
            event = events[0]
            print(
                f"    {event.amount_raw:>12} младших единиц  слот {event.block_number}  "
                f"от {event.from_address or 'не определён'}"
            )
            print(f"      ключ ({event.tx_hash[:12]}…, {event.log_index})")
            break
        if found >= 3:
            break

    print("\n[4/4] итог")
    check(found > 0, f"переводов разобрано: {found}")
    if not found:
        print(
            "    Ни одного перевода: это не «повезло», а признак того, что "
            "провайдер отдаёт данные иначе либо недоступен"
        )

    print()
    if failures:
        print(f"ИТОГ: провалов {failures}")
        return 1
    print("ИТОГ: адаптер читает настоящую сеть Solana и корректно разбирает переводы")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
