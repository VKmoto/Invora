"""Проверка узлов Tron: какие годятся для чтения блоков.

ЗАЧЕМ СКРИПТ, А НЕ СПИСОК В ДОКУМЕНТАЦИИ. Годных узлов мало, и списки
в интернете вводят в заблуждение: почти все «Tron RPC» — это eth-совместимый
JSON-RPC (для EVM-кошельков), а нашему адаптеру нужен HTTP API Tron — пути
`/wallet/getnowblock`, `/wallet/getblockbynum`,
`/wallet/gettransactioninfobyblocknum`. На такой путь JSON-RPC узел отвечает
404 или 400, то есть в списке он есть, а работать не будет.

ПОЧЕМУ ПРОВЕРЯТЬ НА СЕРВЕРЕ. Доступность узла зависит от сети: то, что
открыто из одной страны, может не открываться из другой, и наоборот. Поэтому
скрипт запускается там, где будет работать сервис, и печатает готовую строку
для `INVORA_TRON_BLOCK_RPC_URLS`.

ЗАПУСК:

    python scripts/check_tron_nodes.py
    python scripts/check_tron_nodes.py --extra https://example.node

Скрипт ничего не меняет: только проверяет и печатает.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from dataclasses import dataclass

import httpx

#: Узлы-кандидаты. Список намеренно короткий: сюда попадает только то, что
#: заведомо отдаёт HTTP API Tron, либо то, что стоит проверить на конкретном
#: сервере. Пополнять его «на всякий случай» узлами из статей бесполезно:
#: большинство из них JSON-RPC.
CANDIDATES: tuple[str, ...] = (
    #: Публичный узел без ключа. Единственный, который отвечал на наш путь
    #: при проверке 16.10 — из двух независимых мест.
    "https://tron-rpc.publicnode.com",
    #: Официальный TronGrid. ТОЛЬКО для адресного чтения (`/v1/...`): у него
    #: суточная квота, и блочное чтение через него эту же квоту и расходует.
    #: В список блочных узлов его ставить не нужно — он здесь для проверки.
    "https://api.trongrid.io",
    #: TronStack: заявлен как публичный HTTP API Tron. Проверить на месте.
    "https://api.tronstack.io",
)

#: Пути, которые обязан уметь узел: ими адаптер читает блоки и их переводы.
HEAD_PATH = "/wallet/getnowblock"
BLOCK_PATH = "/wallet/getblockbynum"
TXS_PATH = "/wallet/gettransactioninfobyblocknum"


@dataclass(frozen=True, slots=True)
class Verdict:
    url: str
    ok: bool
    detail: str


async def probe(url: str, *, timeout: float = 15.0) -> Verdict:
    """Проверить один узел тремя запросами, которые делает адаптер."""
    base = url.rstrip("/")
    async with httpx.AsyncClient(timeout=timeout) as client:
        try:
            head = await client.post(base + HEAD_PATH, json={})
        except httpx.HTTPError as exc:
            return Verdict(url, False, f"нет связи: {type(exc).__name__}")
        if head.status_code != 200:
            return Verdict(
                url,
                False,
                f"{HEAD_PATH}: HTTP {head.status_code} "
                "(вероятно, это eth-JSON-RPC, а не HTTP API Tron)",
            )
        try:
            number = int(head.json()["block_header"]["raw_data"]["number"])
        except (KeyError, TypeError, ValueError, json.JSONDecodeError):
            return Verdict(url, False, f"{HEAD_PATH}: ответ не похож на блок")

        block = await client.post(base + BLOCK_PATH, json={"num": number - 1})
        if block.status_code != 200 or not block.json():
            return Verdict(url, False, f"{BLOCK_PATH}: HTTP {block.status_code}")

        txs = await client.post(base + TXS_PATH, json={"num": number - 1})
        if txs.status_code != 200:
            return Verdict(url, False, f"{TXS_PATH}: HTTP {txs.status_code}")

        count = len(txs.json()) if isinstance(txs.json(), list) else 0
        return Verdict(url, True, f"блок {number}, переводов в блоке: {count}")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--extra",
        action="append",
        default=[],
        metavar="URL",
        help="дополнительный узел для проверки (можно повторять)",
    )
    parser.add_argument(
        "--timeout", type=float, default=15.0, help="таймаут запроса, секунд"
    )
    return parser


async def run(urls: list[str], *, timeout: float) -> list[Verdict]:
    return list(await asyncio.gather(*(probe(url, timeout=timeout) for url in urls)))


def usable_for_blocks(verdicts: list[Verdict]) -> list[str]:
    """Узлы, которые годятся в список БЛОЧНОГО чтения.

    TronGrid отвечает и работает, но в этот список не идёт: его суточную квоту
    расходует адресный режим (`/v1/...`), а блочное чтение через него добьёт
    ту же квоту — и вечером откажет уже адресное чтение, то есть основное.
    """
    return [
        verdict.url
        for verdict in verdicts
        if verdict.ok and "trongrid" not in verdict.url
    ]


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    urls = list(CANDIDATES) + list(args.extra)
    verdicts = asyncio.run(run(urls, timeout=args.timeout))

    print("узел | результат")
    for verdict in verdicts:
        # Значки — только ASCII: консоль Windows в кодовой странице 1251
        # не принимает даже галочку и падает на печати (проверено).
        mark = "[+]" if verdict.ok else "[-]"
        print(f"{mark} {verdict.url} | {verdict.detail}")

    good = usable_for_blocks(verdicts)
    print()
    if good:
        print("Годятся для INVORA_TRON_BLOCK_RPC_URLS (через запятую):")
        print(",".join(good))
    else:
        print(
            "Ни один узел не ответил. Проверьте доступ из сети сервера "
            "и добавьте свои адреса через --extra."
        )
    return 0 if good else 1


if __name__ == "__main__":
    sys.exit(main())
