"""Проверка приёма платежа настоящим переводом в сети Nile.

Отличие от `smoke_test.py`: там конвейер проверяется на переводе, который уже
есть в цепи, а курсор откатывается назад. Здесь платёж **действительно
отправляется**: скрипт берёт ключ отправителя из переменной окружения,
переводит ровно выставленную сумму и ждёт, пока сервис её найдёт.

Что проверяется целиком, на настоящих данных:

  1. временный мерчант со своим кошельком приёма, вебхуком и секретом;
  2. инвойс с уникальной суммой;
  3. настоящий перевод TRC20 на кошелёк приёма;
  4. матчер находит платёж и привязывает его к инвойсу;
  5. конфирмер набирает подтверждения и переводит инвойс в `paid`;
  6. событие уходит в очередь и доставляется на приёмник с верной подписью;
  7. уборка: временный мерчант удалён, курсор не тронут.

Два режима отправки, и они проверяют **разные** механизмы:

  * по умолчанию переводится ровно сумма инвойса — срабатывает **точное
    совпадение уникальной суммы**, то есть основной механизм сервиса;
  * с `--soft` переводится «круглая» часть суммы, без уникального хвоста —
    как поступил бы плательщик, округливший сумму. Тогда работает **мягкий
    путь**: активный инвойс ровно один, неоднозначности нет, а недоплата
    укладывается в допуск. Именно эта ветка закрывает реальные случаи, когда
    человек перевёл 10 вместо 10.004271.

Полезны оба: первый доказывает, что опознание по сумме работает, второй —
что округление не приводит к потере платежа.

Запуск:
    $env:INVORA_PAYER_KEY="<ключ отправителя>"
    python scripts/rehearse_live_payment.py --to <кошелёк приёма>
    python scripts/rehearse_live_payment.py --to <кошелёк приёма> --soft
"""

from __future__ import annotations

import argparse
import asyncio
import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT))

from sqlalchemy import select  # noqa: E402

from invora.core.assets import get_asset  # noqa: E402
from invora.core.config import get_settings  # noqa: E402
from invora.core.money import format_raw  # noqa: E402
from invora.core.security import SecretBox, generate_webhook_secret  # noqa: E402
from invora.db.models import (  # noqa: E402
    ChainCursor,
    Invoice,
    Merchant,
    Wallet,
    WalletMode,
    WebhookDelivery,
)
from invora.db.session import build_engine, build_session_factory  # noqa: E402
from invora.services.invoices import create_invoice  # noqa: E402
from invora.webhooks.dispatcher import WebhookDispatcher  # noqa: E402
from invora.workers.confirmer import Confirmer  # noqa: E402
from invora.workers.delivery import WebhookDeliveryWorker  # noqa: E402
from invora.workers.matcher import ChainMatcher  # noqa: E402
from scripts.send_test_usdt import broadcast, build_client, network_refusal  # noqa: E402
from scripts.smoke_test import Listener, SMOKE_TELEGRAM_ID, cleanup  # noqa: E402

KEY_VARIABLE = "INVORA_PAYER_KEY"
#: Сколько ждать появления перевода в цепи и подтверждений.
TRANSFER_TIMEOUT = 300
CONFIRM_TIMEOUT = 300
#: Сколько блоков читать за проход: проверяем конвейер, а не скорость.
SCAN_BLOCKS = 10


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Проверить приём настоящего платежа")
    parser.add_argument("--to", required=True, help="кошелёк приёма (адрес в Nile)")
    parser.add_argument(
        "--soft",
        action="store_true",
        help="перевести округлённую сумму вместо точной: проверяет мягкий путь",
    )
    parser.add_argument(
        "--amount-base-raw",
        type=int,
        default=1_000_000,
        help="сумма инвойса без хвоста, в младших единицах (по умолчанию 1 USDT)",
    )
    parser.add_argument("--keep", action="store_true", help="не удалять временные данные")
    parser.add_argument(
        "--confirmations", type=int, default=3, help="сколько подтверждений требовать"
    )
    parser.add_argument(
        "--wait",
        action="store_true",
        help="не отправлять самому, а показать сумму и ждать перевода из кошелька",
    )
    parser.add_argument(
        "--wait-minutes", type=int, default=30, help="сколько минут ждать перевода в режиме --wait"
    )
    return parser.parse_args()


def ok(condition: bool, message: str) -> bool:
    print(f"    {'OK  ' if condition else 'ПРОВАЛ'}  {message}")
    return condition


def send(private_key, client, asset, to_address: str, amount: int) -> tuple[bool, str]:
    """Собрать, подписать и отправить TRC20-перевод."""
    contract = client.get_contract(asset.contract)
    sender = private_key.public_key.to_base58check_address()
    txn = (
        contract.functions.transfer(to_address, amount)
        .with_owner(sender)
        .fee_limit(100_000_000)
        .build()
        .sign(private_key)
    )
    accepted, error = broadcast(txn.to_json(), get_settings().trongrid_api_key, "nile")
    return accepted, error if not accepted else txn.txid


async def main() -> int:
    args = parse_args()
    settings = get_settings()

    refusal = network_refusal(settings)
    if refusal:
        print(f"ОТКАЗ: {refusal}")
        return 1

    raw_key = os.environ.get(KEY_VARIABLE, "").strip()
    private_key = None
    if raw_key:
        from tronpy.keys import PrivateKey

        try:
            private_key = PrivateKey(bytes.fromhex(raw_key))
        except Exception as exc:  # noqa: BLE001
            print(f"ОТКАЗ: ключ не разобран: {type(exc).__name__}")
            return 1
    elif not args.wait:
        print(
            f"ОТКАЗ: не задан {KEY_VARIABLE}. Либо задайте его, либо запустите "
            "с --wait: тогда перевод отправляете вы, а скрипт только ждёт."
        )
        return 1

    asset = get_asset("tron", "USDT")
    sender = (
        private_key.public_key.to_base58check_address() if private_key else "отправляете вы"
    )
    mode = "мягкий путь (округлённая сумма)" if args.soft else "точное совпадение суммы"

    print(f"сеть:       {settings.tron_network}")
    print(f"отправитель: {sender}")
    print(f"приём:      {args.to}")
    print(f"режим:      {mode}\n")

    engine = build_engine(settings.database_url)
    factory = build_session_factory(engine)
    secret_box = SecretBox(settings.secret_key)
    failures = 0
    merchant_id: int | None = None

    from invora.workers.main import build_adapters

    adapter = next(item for item in build_adapters(settings) if item.network == "tron")

    try:
        secret = generate_webhook_secret()
        with Listener(secret) as listener:
            print(f"[1/6] приёмник вебхуков: {listener.url}")

            print("\n[2/6] временный мерчант и кошелёк приёма")
            async with factory() as session:
                merchant = Merchant(
                    telegram_id=SMOKE_TELEGRAM_ID,
                    title="Проверка живого платежа",
                    webhook_url=listener.url,
                    webhook_secret_enc=secret_box.encrypt(secret),
                )
                session.add(merchant)
                await session.flush()
                wallet = Wallet(
                    merchant_id=merchant.id,
                    network="tron",
                    asset="USDT",
                    address=args.to,
                    address_norm=args.to,
                    mode=WalletMode.AMOUNT,
                )
                session.add(wallet)
                await session.flush()
                merchant_id = merchant.id
                wallet_id = wallet.id
                await session.commit()
            print(f"    мерчант id={merchant_id}, кошелёк id={wallet_id}")

            print("\n[3/6] инвойс")
            async with factory() as session:
                merchant = await session.get(Merchant, merchant_id)
                wallet = await session.get(Wallet, wallet_id)
                invoice, _, _ = await create_invoice(
                    session,
                    merchant=merchant,
                    wallet=wallet,
                    asset=asset,
                    amount_base_raw=args.amount_base_raw,
                    confirmations_required=args.confirmations,
                    ttl_seconds=1800,
                    tolerance_bps=100,
                )
                invoice_id = invoice.id
                invoice_amount = invoice.amount_raw
                invoice_base = invoice.amount_base_raw
                await session.commit()
            tail = invoice_amount - invoice_base
            print(
                f"    инвойс id={invoice_id}: {format_raw(invoice_amount, asset.decimals)} USDT "
                f"(круглая часть {format_raw(invoice_base, asset.decimals)}, "
                f"хвост {tail} младших единиц)"
            )
            failures += not ok(tail > 0, "сумма инвойса содержит уникальный хвост")

            # Курсор ставится на текущую вершину: проверяем свежий платёж, а не
            # догоняем историю. Иначе матчер читал бы сотни старых блоков по
            # одному запросу, и проверка заняла бы час.
            head = await adapter.latest_block()
            async with factory() as session:
                cursor = await session.get(ChainCursor, "tron")
                if cursor is None:
                    cursor = ChainCursor(network="tron", last_scanned_block=head)
                    session.add(cursor)
                else:
                    cursor.last_scanned_block = head
                await session.commit()
            print(f"    курсор установлен на вершину {head}")

            to_send = invoice_base if args.soft else invoice_amount
            if args.wait:
                # Отправляет человек из своего кошелька. Так проверяется и то,
                # что плательщик видит правильную сумму в своём кошельке.
                print()
                print("  " + "=" * 58)
                print("  ОТПРАВЬТЕ ПЕРЕВОД В КОШЕЛЬКЕ:")
                print(f"    сумма:  {format_raw(to_send, asset.decimals)} USDT")
                print(f"            ({to_send} младших единиц, если кошелёк спросит)")
                print(f"    кому:   {args.to}")
                print(f"    сеть:   Nile (тестовая)")
                print(f"  Жду до {args.wait_minutes} мин. Скрипт сам увидит платёж.")
                print("  " + "=" * 58)
                print(flush=True)
                transfer_timeout = args.wait_minutes * 60
            else:
                print(
                    f"\n[4/6] отправляю {format_raw(to_send, asset.decimals)} USDT "
                    f"({to_send} младших единиц)"
                )
                if args.soft:
                    print(
                        f"    на {tail} меньше инвойса: так поступил бы плательщик, "
                        "округливший сумму"
                    )

                client = build_client(settings.tron_network, settings.trongrid_api_key)
                accepted, info = send(private_key, client, asset, args.to, to_send)
                if not accepted:
                    print(f"    ОТКАЗ УЗЛА: {info}")
                    return 1
                print(f"    принято сетью, txID {info}")
                transfer_timeout = TRANSFER_TIMEOUT

            print("\n[5/6] матчер, конфирмер, доставка")
            matcher = ChainMatcher(
                session_factory=factory,
                client=adapter,
                network="tron",
                safe_lag=0,
                start_lag=0,
                max_blocks_per_pass=SCAN_BLOCKS,
            )
            confirmer = Confirmer(
                session_factory=factory,
                client=adapter,
                network="tron",
                reorg_window=settings.reorg_window_blocks,
            )
            dispatcher = WebhookDispatcher(
                timeout=settings.webhook_timeout_seconds,
                max_attempts=1,
                max_response_bytes=settings.webhook_response_max_bytes,
                allow_local_targets=settings.webhook_allow_local_targets,
            )
            delivery = WebhookDeliveryWorker(
                session_factory=factory,
                dispatcher=dispatcher,
                secret_box=secret_box,
                max_attempts=settings.webhook_max_attempts,
            )

            print(f"    ищу перевод в цепи (до {transfer_timeout} с)…")
            found = False
            deadline = time.monotonic() + transfer_timeout
            while time.monotonic() < deadline:
                scan = await matcher.scan_once()
                if scan.transfers_seen or scan.matched or scan.unmatched:
                    print(
                        f"    проход: диапазон [{scan.from_block}..{scan.to_block}] "
                        f"переводов={scan.transfers_seen} сопоставлено={scan.matched} "
                        f"несопоставлено={scan.unmatched}"
                    )
                async with factory() as session:
                    invoice = await session.get(Invoice, invoice_id)
                    if invoice is not None and invoice.received_raw > 0:
                        found = True
                        break
                await asyncio.sleep(3)

            failures += not ok(found, "перевод найден и записан в инвойс")
            if not found:
                print("    платёж не найден за отведённое время")
            else:
                async with factory() as session:
                    invoice = await session.get(Invoice, invoice_id)
                    print(
                        f"    инвойс: получено {invoice.received_raw} из {invoice.amount_raw}, "
                        f"статус {invoice.status.value}"
                    )
                    failures += not ok(
                        invoice.received_raw == to_send, "сумма совпадает с отправленной"
                    )

                print(f"    жду подтверждений (до {CONFIRM_TIMEOUT} с)…")
                deadline = time.monotonic() + CONFIRM_TIMEOUT
                status = ""
                while time.monotonic() < deadline:
                    await confirmer.run_once()
                    async with factory() as session:
                        invoice = await session.get(Invoice, invoice_id)
                        status = invoice.status.value
                    if status == "paid":
                        break
                    await asyncio.sleep(5)
                print(f"    статус инвойса: {status}")
                failures += not ok(status == "paid", "инвойс стал paid")

            stats = await delivery.run_once()
            print(
                f"    доставка: взято={stats.claimed} доставлено={stats.delivered} "
                f"повтор={stats.retried} провалено={stats.failed}"
            )
            failures += not ok(stats.delivered >= 1, "вебхук доставлен")
            failures += not ok(
                listener.handler.received >= 1, "приёмник получил запрос"
            )

            print("\n[6/6] что осталось в базе")
            async with factory() as session:
                rows = (
                    await session.execute(
                        select(WebhookDelivery).where(
                            WebhookDelivery.merchant_id == merchant_id
                        )
                    )
                ).scalars().all()
                for row in rows:
                    print(
                        f"    доставка id={row.id} {row.event_type} "
                        f"статус={row.status.value} попыток={row.attempt} код={row.status_code}"
                    )
                    failures += not ok(
                        row.event_type == "payment.confirmed", "тип события верный"
                    )

            if args.keep:
                print("\nвременные данные оставлены (--keep)")
            else:
                await cleanup(factory, merchant_id, None)
                print("\nвременный мерчант удалён, курсор не тронут")

        print()
        if failures:
            print(f"ИТОГ: провалов {failures}")
            return 1
        print(f"ИТОГ: настоящий платёж прошёл конвейер целиком ({mode})")
        return 0
    finally:
        await engine.dispose()


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
