"""Завести мерчанта, кошелёк и API-ключ без Telegram.

Зачем: обычный путь онбординга — бот. Но при локальной разработке Telegram
из российской сети недоступен без VPN, а проверить сервис нужно. Скрипт
делает то же самое напрямую через сервисный слой: тем же кодом, что и бот,
поэтому результат не отличается от настоящего онбординга.

Скрипт **только для разработки**. Он работает с той базой, которая указана
в `.env`: если там прод, то он заведёт мерчанта в проде. Для прогона
репетиции это как раз то, что нужно, но запускать его «на всякий случай»
не следует.

Запуск:
    python scripts/dev_merchant.py --address <адрес TRON>
    python scripts/dev_merchant.py --address <адрес> --webhook http://127.0.0.1:9000/invora/webhook
    python scripts/dev_merchant.py --address <адрес> --telegram-id 123456
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from invora.core.config import get_settings  # noqa: E402
from invora.core.security import SecretBox  # noqa: E402
from invora.db.models import WalletMode  # noqa: E402
from invora.db.session import (  # noqa: E402
    build_engine,
    build_session_factory,
    init_models,
)
from invora.services.merchants import (  # noqa: E402
    MerchantError,
    add_wallet,
    get_or_create_merchant,
    issue_api_key,
    set_webhook,
)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Завести мерчанта для разработки")
    parser.add_argument("--address", required=True, help="адрес кошелька приёма")
    parser.add_argument("--network", default="tron", help="сеть (по умолчанию tron)")
    parser.add_argument("--asset", default="USDT", help="актив (по умолчанию USDT)")
    parser.add_argument("--telegram-id", type=int, default=None, help="Telegram ID владельца")
    parser.add_argument("--title", default="Тестовый мерчант", help="название")
    parser.add_argument("--webhook", default=None, help="URL вебхука")
    return parser.parse_args()


def describe_url(url: str) -> str:
    """DSN без пароля: вывод скрипта попадает в переписку и логи."""
    if "@" not in url:
        return url
    scheme, rest = url.split("://", 1)
    credentials, host = rest.rsplit("@", 1)
    return f"{scheme}://{credentials.split(':', 1)[0]}:***@{host}"


async def main() -> int:
    args = parse_args()
    settings = get_settings()

    if settings.is_production:
        print("ОТКАЗ: INVORA_ENV=production. Скрипт только для разработки.")
        return 1

    telegram_id = args.telegram_id
    if telegram_id is None:
        admins = list(settings.admin_telegram_ids)
        telegram_id = admins[0] if admins else 900_000_001

    print(f"база:  {describe_url(settings.database_url)}")
    print(f"сеть:  {settings.tron_network}")

    engine = build_engine(settings.database_url)
    if settings.is_sqlite:
        await init_models(engine)
    factory = build_session_factory(engine)

    try:
        async with factory() as session:
            merchant, created = await get_or_create_merchant(
                session, telegram_id, title=args.title
            )
            print(f"мерчант: id={merchant.id} "
                  f"({'создан' if created else 'уже был'}) telegram={telegram_id}")

            try:
                wallet = await add_wallet(
                    session,
                    merchant,
                    network=args.network,
                    asset_symbol=args.asset,
                    address=args.address,
                    mode=WalletMode.AMOUNT,
                )
            except MerchantError as exc:
                print(f"кошелёк не добавлен: {exc}")
                await session.rollback()
                return 1
            print(f"кошелёк: id={wallet.id} {wallet.network}:{wallet.asset} "
                  f"{wallet.address_norm}")

            if args.webhook:
                try:
                    setup = await set_webhook(
                        session,
                        merchant,
                        url=args.webhook,
                        secret_box=SecretBox(settings.secret_key),
                    )
                except MerchantError as exc:
                    print(f"вебхук не задан: {exc}")
                    return 1
                print(f"вебхук: {setup.url if setup else 'снят'}")
                if setup and setup.secret:
                    print(f"  секрет: {setup.secret}")

            issued = await issue_api_key(session, merchant, label="для репетиции")
            await session.commit()

            print(f"\nAPI-ключ (показывается один раз):\n  {issued.full_key}")
            print("\nПроверка:")
            print(f'  curl -H "Authorization: Bearer {issued.full_key}" '
                  "http://127.0.0.1:8000/v1/invoices")
    finally:
        await engine.dispose()
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
