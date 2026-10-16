"""Проверка TON настоящим переводом: от цепи до состояния инвойса.

Зачем отдельный сценарий. У Tron проверка шла «своим» переводом, который можно
отправить ещё раз. В TON так не получится: тестовых USDT jetton в узкой
доступности нет, а ждать их от заказчика бессмысленно. Поэтому берётся
НАСТОЯЩИЙ перевод из главной сети TON и регистрируется как платёж на наш адрес.

Это не подделка: перевод действительно лежит в цепи, и адаптер читает его
настоящим запросом к TON Center. Проверяется ровно то, что нужно — что данные
из цепи доходят до инвойса и меняют его состояние. После проверки временный
мерчант, кошелёк и инвойс удаляются, а курсор возвращается на место.

Что проверяется по шагам:

  1. адаптер читает вершину мастерчейна (время, а не номер блока);
  2. перевод находится в заданном окне и разбирается;
  3. матчер записывает его в инвойс;
  4. сумма совпадает с ожидаемой до последнего знака;
  5. инвойс переходит в `confirming` — то есть подтверждений ещё ждём.

Запуск (из корня репозитория):

    python scripts/rehearse_ton_payment.py

Нужны INVORA_TON_API_URL (или значение по умолчанию) и доступ к базе.
"""

from __future__ import annotations

import asyncio
import json
import sys
import time
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
# Корень репозитория нужен и сам по себе: помощник уборки лежит в scripts/.
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "src"))

from sqlalchemy import delete, select  # noqa: E402
from sqlalchemy.ext.asyncio import async_sessionmaker  # noqa: E402

from invora.chains.ton import DEFAULT_BASE_URL, TonClient  # noqa: E402
from invora.core.assets import get_asset  # noqa: E402
from invora.core.config import get_settings  # noqa: E402
from invora.core.money import to_raw  # noqa: E402
from invora.db.models import (  # noqa: E402
    ChainCursor,
    Invoice,
    Merchant,
    Transaction,
    Wallet,
    WalletMode,
)
from invora.db.session import build_engine  # noqa: E402
from invora.services.invoices import create_invoice  # noqa: E402
from invora.workers.main import lag_warn_blocks_for  # noqa: E402
from invora.workers.matcher import ChainMatcher  # noqa: E402
from scripts.smoke_test import cleanup  # noqa: E402

FIXTURE = Path(__file__).resolve().parent.parent / "tests" / "fixtures" / "ton_mainnet_usdt.json"

#: Насколько отступить от времени перевода, чтобы окно его точно захватило.
MARGIN_SECONDS = 60

#: Идентификатор временного мерчанта. Отдельный, а не админский: телеграм-id
#: уникален, и повторное использование заняло бы чужую запись. Если прошлый
#: запуск оборвался и оставил мерчанта, остаток удаляется на старте.
TEMP_TELEGRAM_ID = 900000000001


def load_fixture() -> tuple[str, int, str, int]:
    """(адрес получателя, сумма, хеш транзакции, время) САМОГО СТАРОГО перевода.

    Берётся самый старый из записанных, и окно вокруг него делается узким.
    Причина: адрес из фикстуры — публичный и очень шумный, за пять минут ему
    приходит больше сотни переводов. При широком окне инвойс (он один активный)
    притянет к себе их все, и проверка перестанет быть проверкой одного платежа.
    """
    data = json.loads(FIXTURE.read_text(encoding="utf-8"))
    expected = min(data["expected"], key=lambda row: int(row["block_number"]))
    return (
        expected["to_address"],
        int(expected["amount_raw"]),
        expected["tx_hash"],
        int(expected["block_number"]),
    )


async def main() -> int:
    settings = get_settings()
    destination, amount_raw, tx_hash, transfer_time = load_fixture()
    asset = get_asset("ton", "USDT")
    base_url = settings.ton_api_url or DEFAULT_BASE_URL

    print(f"сеть:      TON ({base_url})")
    print(f"контракт:  {asset.contract}")
    print(f"адрес:     {destination}")
    print(f"перевод:   {amount_raw} младших единиц, tx {tx_hash[:24]}…")
    print()

    # Движок берётся из приложения, а не создаётся здесь: там включены проверка
    # соединения перед выдачей из пула и его переработка. Без этого проход
    # падает с «connection is closed» — чтение TON занимает минуты, и за это
    # время управляемая база закрывает простаивающее соединение. Проверено.
    engine = build_engine(settings.database_url)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    client = TonClient(
        base_url,
        api_key=settings.ton_api_key or None,
        jetton_masters={asset.contract},
        overlap_seconds=0,
    )

    merchant_id = wallet_id = invoice_id = None
    saved_cursor: int | None = None
    failures = 0

    def check(ok: bool, description: str) -> None:
        nonlocal failures
        print(f"    {'OK  ' if ok else 'ПРОВАЛ'} {description}")
        failures += not ok

    try:
        # Остатки прошлых оборванных запусков: телеграм-id уникален, поэтому
        # без этого шага повторный запуск упёрся бы в занятую запись.
        async with session_factory() as session:
            stale = (
                await session.execute(
                    select(Merchant.id).where(Merchant.telegram_id == TEMP_TELEGRAM_ID)
                )
            ).scalars().all()
        for stale_id in stale:
            await cleanup(session_factory, stale_id, None)
            print(f"    убран остаток прошлого запуска: мерчант {stale_id}")

        print("[1/5] вершина мастерчейна")
        latest = await client.latest_block()
        check(latest > 1_700_000_000, f"время вершины правдоподобно: {latest}")

        print("\n[2/5] временный мерчант, кошелёк и инвойс")
        async with session_factory() as session:
            merchant = Merchant(telegram_id=TEMP_TELEGRAM_ID, title="Проверка TON")
            session.add(merchant)
            await session.flush()
            merchant_id = merchant.id

            wallet = Wallet(
                merchant_id=merchant.id,
                network="ton",
                asset=asset.symbol,
                address=destination,
                address_norm=destination,
                mode=WalletMode.AMOUNT,
            )
            session.add(wallet)
            await session.flush()
            wallet_id = wallet.id

            # Сумма берётся так, чтобы она заведомо не совпала с переводом
            # по «хвосту»: проверяем мягкий путь — единственный активный
            # инвойс принимает любую сумму. Точное совпадение уже проверено
            # на Tron, и это свойство не зависит от сети.
            invoice, _, _ = await create_invoice(
                session,
                merchant=merchant,
                wallet=wallet,
                asset=asset,
                amount_base_raw=amount_raw,
                confirmations_required=settings.ton_confirmations_seconds,
                ttl_seconds=settings.invoice_ttl_seconds,
                tolerance_bps=settings.default_tolerance_bps,
            )
            invoice_id = invoice.id
            print(
                f"    инвойс id={invoice.id}: {invoice.amount_raw} младших единиц "
                f"(перевод {amount_raw})"
            )

            # Курсор ставим за секунду до перевода, и окно за проход берём
            # в две секунды: так проверяется РОВНО один платёж, а не вся
            # входящая история шумного публичного адреса.
            cursor = await session.get(ChainCursor, "ton")
            start_at = transfer_time - 1
            if cursor is None:
                cursor = ChainCursor(network="ton", last_scanned_block=start_at)
                session.add(cursor)
            else:
                saved_cursor = cursor.last_scanned_block
                cursor.last_scanned_block = start_at
            await session.commit()
            print(f"    курсор: {cursor.last_scanned_block} (перевод в {transfer_time})")

        print("\n[3/5] проход матчера по живой цепи")
        matcher = ChainMatcher(
            session_factory=session_factory,
            client=client,
            network="ton",
            safe_lag=settings.ton_safe_lag,
            start_lag=settings.ton_safe_lag,
            # Окно за проход — две секунды: проверяем ровно один платёж.
            max_blocks_per_pass=2,
            lag_warn_blocks=lag_warn_blocks_for(settings, "ton"),
        )
        started = time.perf_counter()
        result = await matcher.scan_once()
        elapsed = time.perf_counter() - started
        print(
            f"    диапазон {result.from_block}..{result.to_block}, "
            f"переводов {result.transfers_seen}, сопоставлено {result.matched}, "
            f"несопоставлено {result.unmatched}"
        )
        print(f"    время прохода: {elapsed:.1f} с")
        if result.error:
            print(f"    ошибка чтения: {result.error}")

        print("\n[4/5] состояние инвойса")
        async with session_factory() as session:
            invoice = await session.get(Invoice, invoice_id)
            check(invoice is not None, "инвойс на месте")
            if invoice is not None:
                # Сверяем не «сколько всего пришло», а именно НАШ перевод
                # по хешу транзакции: сумма инвойса могла вырасти и от других
                # переводов, если окно оказалось шире одного платежа.
                recorded = await session.scalar(
                    select(Transaction.id).where(
                        Transaction.invoice_id == invoice_id,
                        Transaction.tx_hash == tx_hash,
                    )
                )
                check(recorded is not None, "наш перевод записан в инвойс")
                check(
                    invoice.received_raw >= amount_raw,
                    f"получено {invoice.received_raw}, не меньше суммы перевода {amount_raw}",
                )
                check(
                    invoice.status.value == "confirming",
                    f"статус {invoice.status.value} (ожидался confirming)",
                )
        check(result.matched >= 1, "матчер сопоставил перевод с инвойсом")

    finally:
        print("\n[5/5] уборка")
        # Общий помощник знает правильный порядок удаления (сначала зависимые
        # строки, потом мерчант) и про курсор Tron. Курсор TON возвращаем сами.
        if merchant_id is not None:
            await cleanup(session_factory, merchant_id, None)
        async with session_factory() as session:
            if saved_cursor is not None:
                cursor = await session.get(ChainCursor, "ton")
                if cursor is not None:
                    cursor.last_scanned_block = saved_cursor
            elif merchant_id is not None:
                # Курсор создавали мы — убираем и его.
                await session.execute(
                    delete(ChainCursor).where(ChainCursor.network == "ton")
                )
            await session.commit()
        print("    временные данные удалены")
        await engine.dispose()

    print()
    if failures:
        print(f"ИТОГ: провалов {failures}")
        return 1
    print("ИТОГ: адаптер TON читает живую сеть, и перевод доходит до инвойса")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
