"""Проверка квоты и предела частоты TronGrid по заголовкам ответа.

ЗАЧЕМ. Сколько запросов даёт наш ключ и что будет при их исчерпании — вопрос
бюджета: от него зависит, сколько кошельков потянет бесплатный тариф и когда
нужен платный. Официальная страница лимитов из России недоступна, а догадки
здесь дороги: ошибка в оценке означает либо лишние деньги, либо пропущенные
платежи. Поэтому вопрос задаётся самому узлу: TronGrid сообщает остаток
суточной квоты и предел частоты в заголовках ответа.

ЧТО ДЕЛАЕТ. Несколько безобидных запросов — вершина цепи и история переводов
по адресу, — и печатает заголовки и итог. Состояние цепи не меняется: оба
запроса только читающие.

КЛЮЧ НЕ ПЕЧАТАЕТСЯ: берётся из `INVORA_TRONGRID_API_KEY` (или из .env),
в вывод попадают только заголовки.

Запуск (лучше на сервере в Amvera — из России TronGrid часто недоступен):

    python scripts/check_trongrid_limits.py
    python scripts/check_trongrid_limits.py --address T...  --rounds 5
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import httpx  # noqa: E402

#: Заголовки, в которых узлы сообщают о квоте. Список шире одного варианта
#: намеренно: имя заголовка — не то, на что стоит опираться в оценке бюджета,
#: и если TronGrid назовёт его иначе, лучше увидеть это глазами.
QUOTA_HEADERS = (
    "ratelimit",
    "rate-limit",
    "retry-after",
    "x-trongrid",
    "quota",
    "remaining",
)

#: Адрес для проверки адресного чтения. Канонический контракт USDT TRC20 —
#: он публичный и всегда с историей переводов.
DEFAULT_ADDRESS = "TR7NHqjeKQxGTCi8q8ZY4pL8otSzgjLj6t"


def quota_headers(headers: httpx.Headers) -> dict[str, str]:
    return {
        name: value
        for name, value in headers.items()
        if any(marker in name.lower() for marker in QUOTA_HEADERS)
    }


async def call(
    client: httpx.AsyncClient, url: str, *, headers: dict, method: str, what: str
) -> httpx.Response | None:
    try:
        if method == "GET":
            return await client.get(url, headers=headers)
        return await client.post(url, json={}, headers=headers)
    except httpx.HTTPError as exc:
        print(f"  {what}: узел недоступен — {type(exc).__name__}: {exc}")
        print(
            "  Это ожидаемо при запуске из России: TronGrid из РФ практически\n"
            "  недоступен. Запустите скрипт на сервере (Amvera) или через VPN."
        )
        return None


async def probe(base: str, address: str, *, key: str, rounds: int) -> int:
    headers = {"TRON-PRO-API-KEY": key} if key else {}
    print(f"узел: {base}")
    print(f"ключ: {'задан' if key else 'НЕ задан (анонимный доступ, лимиты ниже)'}")
    print()

    seen: dict[str, str] = {}
    problems = 0
    async with httpx.AsyncClient(timeout=20.0, follow_redirects=False) as client:
        for number in range(1, rounds + 1):
            response = await call(
                client,
                f"{base}/wallet/getnowblock",
                headers=headers,
                method="POST",
                what=f"вершина цепи, попытка {number}",
            )
            if response is None:
                return 1
            found = quota_headers(response.headers)
            seen.update(found)
            print(f"  вершина цепи: HTTP {response.status_code} {found or ''}")
            if response.status_code == 429:
                problems += 1
                print("  лимит частоты достигнут — ключ или тариф упирается уже сейчас")
                break
            await asyncio.sleep(0.6)

        response = await call(
            client,
            f"{base}/v1/accounts/{address}/transactions/trc20"
            "?only_to=true&only_confirmed=true&limit=1",
            headers=headers,
            method="GET",
            what="адресное чтение",
        )
        if response is not None:
            found = quota_headers(response.headers)
            seen.update(found)
            print(f"  адресное чтение: HTTP {response.status_code} {found or ''}")
            if response.status_code == 429:
                problems += 1

    print()
    if seen:
        print("Квота по заголовкам ответа:")
        for name, value in sorted(seen.items()):
            print(f"  {name}: {value}")
        print()
        print(
            "Это и есть настоящие числа вашего тарифа: остаток суточной квоты\n"
            "и предел частоты. Сравните их с расходом сервиса:\n"
            "  17 280 + 11 520 × (число кошельков) запросов в сутки\n"
            "при интервале чтения 15 секунд (INVORA_MATCHER_INTERVAL_SECONDS)."
        )
    else:
        print(
            "Узел не сообщил о квоте в заголовках. Посмотрите остаток в панели\n"
            "TronGrid (dashboard → Usage) и задайте платный тариф, если расхода\n"
            "не хватает: расход сервиса — 17 280 + 11 520 × кошельков в сутки."
        )
    return 1 if problems else 0


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Квота и лимит частоты TronGrid")
    parser.add_argument(
        "--rpc",
        default="https://api.trongrid.io",
        help="адрес узла TronGrid (по умолчанию mainnet)",
    )
    parser.add_argument(
        "--address",
        default=DEFAULT_ADDRESS,
        help="адрес для проверки адресного чтения",
    )
    parser.add_argument(
        "--rounds", type=int, default=3, help="сколько раз запросить вершину цепи"
    )
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    from invora.core.config import get_settings

    key = get_settings().trongrid_api_key
    return asyncio.run(
        probe(args.rpc.rstrip("/"), args.address, key=key, rounds=max(1, args.rounds))
    )


if __name__ == "__main__":
    raise SystemExit(main())
