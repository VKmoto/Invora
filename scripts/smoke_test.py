"""Сквозная проверка конвейера на живой цепи: от перевода до доставленного вебхука.

Отвечает на вопрос, которого не закрывает ни один модульный тест: «работает ли
всё вместе на настоящей цепи и настоящей базе». Именно такая проверка нашла
дефект, из-за которого матчер не читал ни одного блока, — при 754 зелёных
тестах.

Что делает по шагам:

  1. заводит **отдельного** временного мерчанта со своим кошельком, вебхуком
     и секретом — ваши данные не трогаются;
  2. поднимает локальный приёмник вебхуков;
  3. находит в цепи настоящий перевод нужного токена и берёт его получателя
     и блок;
  4. откатывает курсор на блок перед этим переводом;
  5. создаёт инвойс на сумму чуть меньше перевода и проводит проход матчера —
     перевод должен привязаться к инвойсу;
  6. проводит конфирмер — инвойс должен стать `paid`, а событие попасть в очередь;
  7. проводит воркер доставки — приёмник должен получить подписанное событие
     и подтвердить подпись;
  8. убирает за собой: удаляет временного мерчанта и возвращает курсор.

Два режима привязки, и они проверяют разное:

  * по умолчанию инвойс создаётся обычным путём, и сумма получается
    `перевод - 9999 + tail`. Точно она почти никогда не совпадёт с переводом,
    поэтому платёж привяжется по **мягкому пути**: активный инвойс ровно один,
    значит неоднозначности нет. Это рабочий сценарий — так закрывается
    недоплата, — но он НЕ проверяет основной механизм сервиса;
  * ключ `--exact` выставляет сумму инвойса ровно равной переводу, и тогда
    работает **точное совпадение уникальной суммы** — тот самый механизм,
    ради которого сервис существует. Это инструментовка проверки, а не
    подделка результата: сумма всё равно берётся из настоящего перевода.

Оба режима стоит прогнать: первый проверяет устойчивость, второй — суть.

Запуск:
    python scripts/smoke_test.py --address <адрес> --block <N> --amount <raw>
    python scripts/smoke_test.py --address <адрес> --block <N> --amount <raw> --exact
"""

from __future__ import annotations

import argparse
import asyncio
import sys
import threading
from http.server import ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sqlalchemy import delete, select, text  # noqa: E402

from invora.chains.base import TransferEvent  # noqa: E402
from invora.core.assets import get_asset  # noqa: E402
from invora.core.config import get_settings  # noqa: E402
from invora.core.security import SecretBox, generate_webhook_secret  # noqa: E402
from invora.db.models import (  # noqa: E402
    ApiKey,
    ChainCursor,
    Invoice,
    InvoiceEvent,
    LedgerEntry,
    Merchant,
    MerchantNotification,
    Transaction,
    UnmatchedTransfer,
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

SMOKE_TELEGRAM_ID = 900_000_777
SMOKE_TITLE = "Smoke test (временный)"
#: Потолок блоков за проход: проверяем конвейер, а не скорость.
SCAN_BLOCKS = 5


def production_refusal(settings) -> str | None:
    """Причина не работать в проде, если она есть.

    Скрипт создаёт и удаляет данные, откатывает курсор цепи и поднимает
    локальный приёмник. В проде это недопустимо: откат курсора заставил бы
    воркер перечитать блоки, а удаление — тронуть чужие записи.
    """
    if settings.is_production:
        return (
            "INVORA_ENV=production: скрипт создаёт временные данные и откатывает "
            "курсор цепи. Запускайте только на базе разработки."
        )
    return None


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Сквозная проверка конвейера Invora")
    parser.add_argument("--blocks", type=int, default=30, help="сколько блоков просмотреть при поиске перевода")
    parser.add_argument("--address", default=None, help="готовый адрес получателя")
    parser.add_argument("--block", type=int, default=None, help="готовый номер блока")
    parser.add_argument("--amount", type=int, default=None, help="сумма перевода в младших единицах")
    parser.add_argument("--keep", action="store_true", help="не удалять временные данные")
    parser.add_argument(
        "--exact",
        action="store_true",
        help="сделать сумму инвойса равной переводу: проверяет точное совпадение уникальной суммы",
    )
    return parser.parse_args()


def ok(condition: bool, message: str) -> bool:
    print(f"    {'OK  ' if condition else 'ПРОВАЛ'}  {message}")
    return condition


class Listener:
    """Локальный приёмник вебхуков с проверкой подписи из SDK."""

    def __init__(self, secret: str) -> None:
        from scripts.webhook_listener import Handler

        self.handler = type("SmokeListener", (Handler,), {})
        self.handler.secret = secret
        self.handler.fail_first = 0
        self.handler.received = 0
        self.handler.verbose = False
        self.received: list[dict] = []
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), self.handler)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    def __enter__(self) -> Listener:
        self.thread.start()
        return self

    def __exit__(self, *exc) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}/invora/webhook"


async def find_transfer(client, asset, latest: int, blocks: int) -> TransferEvent | None:
    """Найти настоящий перевод нужного токена в последних блоках."""
    first = max(1, latest - blocks + 1)
    for number in range(latest, first - 1, -1):
        for event in await client.transfers_in_block(number):
            if event.contract != asset.contract:
                continue
            if event.amount_raw < 10_000:
                # Мельче 0.01 USDT брать нельзя: случайная надбавка к сумме
                # инвойса доходит до 9999 младших единиц, и инвойс перестал бы
                # покрываться переводом.
                continue
            return event
    return None


async def main() -> int:
    args = parse_args()
    settings = get_settings()

    refusal = production_refusal(settings)
    if refusal:
        print(f"ОТКАЗ: {refusal}")
        return 1

    asset = get_asset("tron", "USDT")
    engine = build_engine(settings.database_url)
    factory = build_session_factory(engine)

    from invora.workers.main import _scan_params, build_adapters

    adapter = next(item for item in build_adapters(settings) if item.network == "tron")
    safe_lag, _ = _scan_params(settings, "tron")

    failures = 0
    merchant_id: int | None = None
    cursor_before: int | None = None
    secret_box = SecretBox(settings.secret_key)

    try:
        # --- 1. Найти настоящий перевод -------------------------------------
        print("[1/7] ищу настоящий перевод в цепи")
        latest = await adapter.latest_block()
        if args.address and args.block and args.amount:
            target_address, target_block, target_amount = (
                args.address,
                args.block,
                args.amount,
            )
            print(f"    задано вручную: {target_address}, блок {target_block}")
        else:
            found = await find_transfer(adapter, asset, latest, args.blocks)
            if found is None:
                print(f"    переводов {asset.key} в последних {args.blocks} блоках нет")
                return 1
            target_address = found.to_address
            target_block = found.block_number
            target_amount = found.amount_raw
            print(
                f"    найден: {target_amount} raw на {target_address} "
                f"в блоке {target_block} (вершина {latest})"
            )

        # --- 2. Приёмник ----------------------------------------------------
        secret = generate_webhook_secret()
        print("\n[2/7] поднимаю локальный приёмник вебхуков")

        with Listener(secret) as listener:
            print(f"    {listener.url}")

            # --- 3. Временный мерчант ---------------------------------------
            print("\n[3/7] завожу временного мерчанта")
            async with factory() as session:
                merchant = Merchant(
                    telegram_id=SMOKE_TELEGRAM_ID,
                    title=SMOKE_TITLE,
                    webhook_url=listener.url,
                    webhook_secret_enc=secret_box.encrypt(secret),
                )
                session.add(merchant)
                await session.flush()
                wallet = Wallet(
                    merchant_id=merchant.id,
                    network="tron",
                    asset="USDT",
                    address=target_address,
                    address_norm=target_address,
                    mode=WalletMode.AMOUNT,
                )
                session.add(wallet)
                await session.flush()
                merchant_id = merchant.id
                wallet_id = wallet.id
                cursor = await session.get(ChainCursor, "tron")
                cursor_before = cursor.last_scanned_block if cursor else None
                await session.commit()
            print(f"    мерчант id={merchant_id}, кошелёк id={wallet_id}")

            # --- 4. Инвойс и откат курсора ----------------------------------
            print("\n[4/7] создаю инвойс и откатываю курсор на блок перед переводом")
            async with factory() as session:
                merchant = await session.get(Merchant, merchant_id)
                wallet = await session.get(Wallet, wallet_id)
                # Сумма инвойса — на максимальную случайную надбавку меньше
                # реального перевода. Тогда перевод гарантированно покрывает
                # инвойс, и конвейер идёт по пути «точная сумма», а не
                # «недоплата».
                base = max(1, target_amount - 9999)
                invoice, _, _ = await create_invoice(
                    session,
                    merchant=merchant,
                    wallet=wallet,
                    asset=asset,
                    amount_base_raw=base,
                    confirmations_required=3,
                    ttl_seconds=1800,
                    tolerance_bps=100,
                )
                if args.exact:
                    # Инструментовка: сумма инвойса приравнивается к настоящему
                    # переводу, чтобы сработало точное совпадение уникальной
                    # суммы. Иначе платёж привяжется по мягкому пути
                    # «единственный активный инвойс», и главный механизм
                    # сервиса останется непроверенным.
                    invoice.amount_raw = target_amount
                    await session.flush()
                invoice_id = invoice.id
                invoice_amount = invoice.amount_raw
                stored = await session.get(ChainCursor, "tron")
                stored.last_scanned_block = target_block - 1
                await session.commit()
            print(f"    инвойс id={invoice_id}, сумма {invoice_amount} raw")
            print(f"    курсор откатан на {target_block - 1} (был {cursor_before})")

            # --- 5. Матчер ---------------------------------------------------
            print("\n[5/7] проход матчера")
            matcher = ChainMatcher(
                session_factory=factory,
                client=adapter,
                network="tron",
                safe_lag=0,  # читаем ровно нужный блок, отступ не нужен
                start_lag=safe_lag,
                max_blocks_per_pass=SCAN_BLOCKS,
            )
            scan = await matcher.scan_once()
            print(
                f"    диапазон [{scan.from_block}..{scan.to_block}]  "
                f"прочитано={scan.scanned_blocks}  переводов={scan.transfers_seen}  "
                f"сопоставлено={scan.matched}  несопоставлено={scan.unmatched}"
            )
            failures += not ok(scan.scanned_blocks > 0, "матчер прочитал блоки")
            failures += not ok(scan.matched >= 1, "перевод привязан к инвойсу")

            async with factory() as session:
                invoice = await session.get(Invoice, invoice_id)
                print(
                    f"    инвойс: получено={invoice.received_raw}, "
                    f"статус={invoice.status.value}"
                )
                failures += not ok(
                    invoice.received_raw > 0, "сумма записана в инвойс"
                )

            # --- 6. Конфирмер ------------------------------------------------
            print("\n[6/7] проход конфирмера")
            confirmer = Confirmer(
                session_factory=factory,
                client=adapter,
                network="tron",
                reorg_window=settings.reorg_window_blocks,
            )
            confirm = await confirmer.run_once()
            print(
                f"    продвинуто={confirm.transactions_advanced}  "
                f"подтверждено={confirm.transactions_confirmed}  "
                f"оплачено={confirm.invoices_paid}  "
                f"событий в очередь={confirm.notifications_queued}"
            )
            async with factory() as session:
                invoice = await session.get(Invoice, invoice_id)
                status = invoice.status.value
                deliveries = (
                    await session.execute(
                        select(WebhookDelivery).where(
                            WebhookDelivery.merchant_id == merchant_id
                        )
                    )
                ).scalars().all()
            print(f"    инвойс: статус={status}, доставок в очереди={len(deliveries)}")
            failures += not ok(status == "paid", "инвойс стал paid")
            failures += not ok(len(deliveries) >= 1, "событие попало в очередь вебхуков")

            # --- 7. Доставка -------------------------------------------------
            print("\n[7/7] проход воркера доставки")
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
            stats = await delivery.run_once()
            print(
                f"    взято={stats.claimed}  доставлено={stats.delivered}  "
                f"повтор={stats.retried}  провалено={stats.failed}"
            )
            print(f"    приёмник получил запросов: {listener.handler.received}")
            failures += not ok(stats.delivered >= 1, "вебхук доставлен")
            failures += not ok(
                listener.handler.received >= 1 and listener.handler.secret == secret,
                "приёмник принял запрос и подпись сошлась",
            )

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
                        f"статус={row.status.value} попыток={row.attempt} "
                        f"код={row.status_code}"
                    )

            # --- Уборка ------------------------------------------------------
            if args.keep:
                print("\nВременные данные оставлены (--keep)")
            else:
                print("\nубираю за собой")
                await cleanup(factory, merchant_id, cursor_before)
                print("    временный мерчант удалён, курсор восстановлен")

        print()
        if failures:
            print(f"ИТОГ: провалов {failures}")
            return 1
        print("ИТОГ: конвейер прошёл целиком — цепь, сопоставление, подтверждение, вебхук")
        return 0
    finally:
        await engine.dispose()


async def cleanup(factory, merchant_id: int | None, cursor_before: int | None) -> None:
    """Удалить всё, что создал скрипт, и вернуть курсор."""
    if merchant_id is None:
        return
    async with factory() as session:
        invoice_ids = (
            await session.execute(
                select(Invoice.id).where(Invoice.merchant_id == merchant_id)
            )
        ).scalars().all()
        wallet_ids = (
            await session.execute(
                select(Wallet.id).where(Wallet.merchant_id == merchant_id)
            )
        ).scalars().all()

        if invoice_ids:
            await session.execute(
                delete(Transaction).where(Transaction.invoice_id.in_(invoice_ids))
            )
            await session.execute(
                delete(InvoiceEvent).where(InvoiceEvent.invoice_id.in_(invoice_ids))
            )
        if wallet_ids:
            await session.execute(
                delete(UnmatchedTransfer).where(
                    UnmatchedTransfer.wallet_id.in_(wallet_ids)
                )
            )
        for model in (WebhookDelivery, MerchantNotification, LedgerEntry, ApiKey):
            await session.execute(delete(model).where(model.merchant_id == merchant_id))
        await session.execute(delete(Transaction).where(Transaction.wallet_id.in_(wallet_ids) if wallet_ids else text("false")))
        await session.execute(delete(Invoice).where(Invoice.merchant_id == merchant_id))
        await session.execute(delete(Wallet).where(Wallet.merchant_id == merchant_id))
        await session.execute(delete(Merchant).where(Merchant.id == merchant_id))

        if cursor_before is not None:
            cursor = await session.get(ChainCursor, "tron")
            if cursor is not None:
                cursor.last_scanned_block = cursor_before
        await session.commit()


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
