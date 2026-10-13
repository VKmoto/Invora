"""Показать фактические индексы базы: SQLite или PostgreSQL.

Нужен для проверки частичных уникальных индексов: если индекс не создан,
уникальность активной суммы перестаёт работать **молча**, и это не проявляется
до первого платежа. Поэтому проверка вынесена в отдельную команду, которую
имеет смысл запускать после каждой миграции — и локально, и на Amvera.

Запуск:
    python scripts/inspect_indexes.py                          # схема из моделей, в памяти
    python scripts/inspect_indexes.py --table invoices
    python scripts/inspect_indexes.py --db sqlite:///./.dev/migrated.db
    python scripts/inspect_indexes.py --db "postgresql://user:pass@host:5432/db"

Для PostgreSQL по умолчанию смотрится схема `public`.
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
#: Проверяются оба диалекта: список один, потому что смысл один.
CRITICAL = {
    "uq_invoice_active_amount",  # уникальность суммы = атрибуция платежа
    "uq_invoice_idempotency",  # повтор запроса не создаёт второй инвойс
    "uq_webhook_dedup",  # одно событие = одно уведомление
    "uq_notification_dedup",  # один сбой = одно сообщение мерчанту
    "ix_webhook_due",  # выборка очереди без полного скана
}

SQLITE_QUERY = """
SELECT name AS index_name, tbl_name AS table_name, sql AS definition
FROM sqlite_master
WHERE type = 'index'
"""

POSTGRES_QUERY = """
SELECT indexname AS index_name, tablename AS table_name, indexdef AS definition
FROM pg_indexes
WHERE schemaname = :schema
"""


def normalize_url(url: str) -> str:
    """Добавить асинхронный драйвер, если его не указали."""
    if url.startswith("postgresql://"):
        return url.replace("postgresql://", "postgresql+asyncpg://", 1)
    if url.startswith("postgres://"):
        return url.replace("postgres://", "postgresql+asyncpg://", 1)
    if url.startswith("sqlite:///"):
        return url.replace("sqlite:///", "sqlite+aiosqlite:///", 1)
    return url


def dialect_of(url: str) -> str:
    return "postgresql" if url.startswith("postgres") else "sqlite"


def describe_url(url: str) -> str:
    """URL без пароля — чтобы случайно не вывести секрет в лог."""
    if "@" not in url:
        return url
    scheme, rest = url.split("://", 1)
    credentials, host = rest.rsplit("@", 1)
    return f"{scheme}://{credentials.split(':', 1)[0]}:***@{host}"


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Показать индексы базы")
    parser.add_argument("--table", default=None, help="только для этой таблицы")
    parser.add_argument(
        "--db",
        default=None,
        help="URL существующей базы. Без него схема создаётся из моделей в памяти",
    )
    parser.add_argument(
        "--from-settings",
        action="store_true",
        help="взять URL из INVORA_DATABASE_URL: не нужно светить пароль в командной строке",
    )
    parser.add_argument(
        "--schema", default="public", help="схема PostgreSQL (по умолчанию public)"
    )
    return parser.parse_args()


async def collect(engine, dialect: str, schema: str, table: str | None) -> list[tuple]:
    if dialect == "postgresql":
        query, params = POSTGRES_QUERY, {"schema": schema}
        if table:
            query = query.replace("WHERE schemaname = :schema",
                                  "WHERE schemaname = :schema AND tablename = :table")
            params["table"] = table
    else:
        query, params = SQLITE_QUERY, {}
        if table:
            query = query.replace("WHERE type = 'index'",
                                  "WHERE type = 'index' AND tbl_name = :table")
            params["table"] = table

    query += " ORDER BY table_name, index_name"
    async with engine.connect() as connection:
        return list((await connection.execute(text(query), params)).all())


async def main() -> int:
    args = parse_args()

    target = args.db
    if args.from_settings:
        from invora.core.config import get_settings

        target = get_settings().database_url
        print(f"проверяется база из настроек: {describe_url(target)}")

    dialect = "sqlite"
    if target:
        url = normalize_url(target)
        dialect = dialect_of(url)
        # Существующая база: схему НЕ создаём, иначе проверка теряет смысл.
        engine = create_async_engine(url)
    else:
        engine = build_engine("sqlite+aiosqlite:///:memory:")
        await init_models(engine)

    try:
        rows = await collect(engine, dialect, args.schema, args.table)
    finally:
        await engine.dispose()

    found = {name for name, _, _ in rows}
    for name, table_name, definition in rows:
        partial = " ЧАСТИЧНЫЙ" if definition and " WHERE " in definition.upper() else ""
        print(f"[{table_name}] {name}{partial}")
        if definition:
            print(f"    {definition}")

    if args.table:
        # Проверять полноту схемы по одной таблице нельзя — это дало бы
        # ложную тревогу о «пропавших» индексах.
        return 0

    if not rows:
        print(f"Индексов не найдено (диалект {dialect}). Миграции накатаны?")

    missing = CRITICAL - found
    print()
    if missing:
        print(f"ОТСУТСТВУЮТ КРИТИЧНЫЕ ИНДЕКСЫ: {', '.join(sorted(missing))}")
        return 1
    print(f"Все критичные индексы на месте ({len(CRITICAL)}).")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
