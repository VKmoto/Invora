"""Показать фактические индексы схемы в SQLite.

Нужен для проверки частичных уникальных индексов: если индекс не создан,
уникальность активной суммы перестаёт работать молча.

Запуск:
    python scripts/inspect_indexes.py                  # схема из моделей, in-memory
    python scripts/inspect_indexes.py --table invoices
    python scripts/inspect_indexes.py --db sqlite:///./.dev/migrated.db
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from sqlalchemy import text  # noqa: E402
from sqlalchemy.ext.asyncio import create_async_engine  # noqa: E402

from invora.db.session import build_engine, init_models  # noqa: E402

#: Индексы, без которых ломается не производительность, а корректность.
CRITICAL = {"uq_invoice_active_amount", "uq_invoice_idempotency", "ix_webhook_due"}


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Показать индексы SQLite")
    parser.add_argument("--table", default=None, help="только для этой таблицы")
    parser.add_argument(
        "--db",
        default=None,
        help="URL существующей базы. Без него схема создаётся из моделей в памяти",
    )
    return parser.parse_args()


async def main() -> int:
    args = parse_args()
    if args.db:
        # Существующая база: схему НЕ создаём, иначе проверка миграции теряет смысл.
        url = args.db.replace("sqlite:///", "sqlite+aiosqlite:///", 1)
        engine = create_async_engine(url)
    else:
        engine = build_engine("sqlite+aiosqlite:///:memory:")
        await init_models(engine)

    query = "SELECT name, tbl_name, sql FROM sqlite_master WHERE type = :kind"
    params: dict[str, str] = {"kind": "index"}
    if args.table:
        query += " AND tbl_name = :table"
        params["table"] = args.table
    query += " ORDER BY tbl_name, name"

    async with engine.connect() as connection:
        rows = (await connection.execute(text(query), params)).all()

    found = {name for name, _, _ in rows}
    for name, tbl_name, sql in rows:
        partial = " ЧАСТИЧНЫЙ" if sql and " WHERE " in sql.upper() else ""
        print(f"[{tbl_name}] {name}{partial}")
        if sql:
            print(f"    {sql}")

    await engine.dispose()

    if args.table:
        # Проверять полноту схемы по одной таблице нельзя — это дало бы
        # ложную тревогу о «пропавших» индексах.
        return 0

    missing = CRITICAL - found
    print()
    if missing:
        print(f"ОТСУТСТВУЮТ КРИТИЧНЫЕ ИНДЕКСЫ: {', '.join(sorted(missing))}")
        return 1
    print(f"Все критичные индексы на месте ({len(CRITICAL)}).")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
