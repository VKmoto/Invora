"""Создать мерчанта, кошелёк и API-ключ для локальной разработки.

Нужен, пока нет Telegram-бота: без него нечем проверить API.

Запуск:
    python scripts/bootstrap_merchant.py --telegram-id 123456 --address TR7NH...
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from invora.chains.base import UnsupportedAddress  # noqa: E402
from invora.chains.tron import normalize_address  # noqa: E402
from invora.core.assets import get_asset  # noqa: E402
from invora.core.config import get_settings  # noqa: E402
from invora.core.security import IssuedApiKey, SecretBox, generate_webhook_secret  # noqa: E402
from invora.db.models import ApiKey, Merchant, Plan, Wallet, WalletMode  # noqa: E402
from invora.db.session import build_engine, build_session_factory, init_models  # noqa: E402


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Завести мерчанта в Invora")
    parser.add_argument("--telegram-id", type=int, required=True, help="Telegram ID владельца бота")
    parser.add_argument("--address", required=True, help="Адрес кошелька мерчанта")
    parser.add_argument("--network", default="tron")
    parser.add_argument("--asset", default="USDT")
    parser.add_argument("--title", default=None, help="Название бота")
    parser.add_argument("--webhook-url", default=None)
    parser.add_argument("--xpub", default=None, help="xpub для HD-режима (пока не реализован)")
    return parser.parse_args()


async def main() -> int:
    args = parse_args()
    settings = get_settings()

    try:
        asset = get_asset(args.network, args.asset)
    except Exception as exc:  # noqa: BLE001
        print(f"Ошибка: {exc}")
        return 2

    try:
        normalized = normalize_address(args.address)
    except UnsupportedAddress as exc:
        print(f"Ошибка адреса: {exc}")
        return 2

    secret_box: SecretBox | None = None
    if settings.secret_key:
        secret_box = SecretBox(settings.secret_key)

    engine = build_engine(settings.database_url)
    if settings.is_sqlite:
        await init_models(engine)
    factory = build_session_factory(engine)

    issued = IssuedApiKey.generate(env="live" if settings.is_production else "test")
    mode = WalletMode.HD if args.xpub else WalletMode.AMOUNT
    if mode is WalletMode.HD:
        print("Внимание: HD-режим ещё не реализован, кошелёк будет непригоден для инвойсов.")

    async with factory() as session:
        merchant = Merchant(
            telegram_id=args.telegram_id,
            title=args.title,
            plan=Plan.FREE,
            webhook_url=args.webhook_url,
        )
        if args.webhook_url and secret_box is not None:
            merchant.webhook_secret_enc = secret_box.encrypt(generate_webhook_secret())
        session.add(merchant)
        await session.flush()

        session.add(
            Wallet(
                merchant_id=merchant.id,
                network=asset.network,
                asset=asset.symbol,
                address=args.address,
                address_norm=normalized,
                mode=mode,
                xpub_enc=(secret_box.encrypt(args.xpub) if args.xpub and secret_box else None),
            )
        )
        session.add(
            ApiKey(
                merchant_id=merchant.id,
                prefix=issued.prefix,
                key_hash=issued.key_hash,
                label="выдан через bootstrap",
            )
        )
        await session.commit()
        merchant_id = merchant.id

    await engine.dispose()

    print(f"Мерчант #{merchant_id} создан, Telegram ID {args.telegram_id}")
    print(f"Кошелёк {asset.key}: {args.address}")
    if normalized != args.address:
        print(f"  нормализованный адрес: {normalized}")
    print()
    print("API-ключ (показывается ОДИН раз, сохраните):")
    print(f"  {issued.full_key}")
    print()
    print("Проверка:")
    print(
        f'  curl -X POST {settings.public_base_url}/v1/invoices '
        f'-H "Authorization: Bearer {issued.full_key}" '
        '-H "Content-Type: application/json" -d \'{"amount":"10"}\''
    )
    if args.webhook_url and secret_box is None:
        print()
        print("ВНИМАНИЕ: INVORA_SECRET_KEY не задан, webhook-секрет не сохранён.")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
