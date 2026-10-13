"""Показать фактические индексы схемы в SQLite.

Нужен для проверки частичных уникальных индексов: если индекс не создан,
уникальность активной суммы перестаёт работать молча.

Запуск: python scripts/inspect_indexes.py [таблица]
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from sqlalchemy import text  # noqa: E402

from invora.db.session import build_engine, init_models  # noqa: E402


async def main(table: str | None) -> None:
    engine = build_engine("sqlite+aiosqlite:///:memory:")
    await init_models(engine)
    query = 'SELECT name, tbl_name, sql FROM sqlite_master WHERE type = :kind'
    params: dict[str, str] = {"kind": "index"}
    if table:
        query += " AND tbl_name = :table"
        params["table"] = table
    query += " ORDER BY tbl_name, name"

    async with engine.connect() as connection:
        rows = (await connection.execute(text(query), params)).all()

    for name, tbl_name, sql in rows:
        partial = " ЧАСТИЧНЫЙ" if sql and " WHERE " in sql.upper() else ""
        print(f"[{tbl_name}] {name}{partial}")
        if sql:
            print(f"    {sql}")
    await engine.dispose()


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1] if len(sys.argv) > 1 else None))
