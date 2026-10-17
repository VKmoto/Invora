"""Показать платёжные ссылки для заданных реквизитов.

ЗАЧЕМ. Ссылки надо проверять на ЖИВОМ кошельке: открывается ли приложение,
подставляются ли адрес и сумма. Проверять удобнее на своих реквизитах, а не
на чужом счёте, поэтому скрипт принимает сеть, актив, адрес и сумму и печатает
все ссылки — те, что годятся кнопкой (https), и те, что только текстом.

ЗАПУСК:

    python scripts/show_payment_links.py --network bsc --asset USDT \
        --address 0x650b5e446edabad7eba7fa7bb2f6119b2630bfbb --amount 10.5
    python scripts/show_payment_links.py --network tron --asset USDT \
        --address TXFBqBbqJommqZf7BV8NNYzePh97UmJodJ --amount 10.5

Сумма — в единицах актива («10.5»), не в младших разрядах. Скрипт ничего
не меняет: только печатает.
"""

from __future__ import annotations

import argparse
import pathlib
import sys

#: Скрипт запускают из корня репозитория (`python scripts/...`), и тогда пакет
#: `invora` не находится: в путь попадает каталог скриптов, а не `src`. Добавляем
#: его сами — так же, как это делают другие скрипты проекта.
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "src"))

from invora.core.assets import get_asset  # noqa: E402
from invora.core.money import to_raw  # noqa: E402
from invora.core.payment_links import payment_links, wallet_title  # noqa: E402


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--network", required=True, help="tron, bsc, ton, solana")
    parser.add_argument("--asset", default="USDT", help="символ актива из реестра")
    parser.add_argument("--address", required=True, help="адрес получателя")
    parser.add_argument("--amount", required=True, help="сумма в единицах актива")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        asset = get_asset(args.network, args.asset)
    except Exception as exc:  # noqa: BLE001 — реестр не знает такой пары
        print(f"актив {args.network}:{args.asset} не найден в реестре: {exc}")
        return 1

    links = payment_links(
        network=args.network,
        contract=asset.contract,
        address=args.address,
        amount_raw=to_raw(args.amount, asset.decimals),
        decimals=asset.decimals,
    )
    if not links:
        print(f"для сети {args.network} ссылок нет")
        return 1

    print("Ссылки, которые можно поставить КНОПКОЙ (https):")
    for link in links:
        if link.is_button_ready:
            print(f"  {wallet_title(link.wallet)}: {link.url}")
    print()
    print("Ссылки, которые годятся только ТЕКСТОМ или в QR (схемы):")
    for link in links:
        if not link.is_button_ready:
            print(f"  {wallet_title(link.wallet)}: {link.url}")
    print()
    print(
        "Проверяйте на телефоне: тапните ссылку и посмотрите, открылся ли кошелёк "
        "с подставленными адресом и суммой."
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
