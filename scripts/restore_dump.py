"""Восстановить базу из `dump.json` резервной копии.

ЗАЧЕМ ОТДЕЛЬНЫЙ СКРИПТ. Инструкция внутри архива обещает восстановление
за полдня — значит она не может ссылаться на «руками разберите JSON».
Скрипт делает это сам: читает дамп, вставляет таблицы в порядке зависимостей
(родители раньше детей, иначе внешние ключи не дадут) и говорит, сколько
строк вставил.

ЗАПУСК. Сначала база должна существовать и миграции применены:

    alembic upgrade head
    python scripts/restore_dump.py dump.json --dsn "$INVORA_DATABASE_URL"

Скрипт НЕ удаляет существующие данные: он вставляет. Для чистой базы это
правильно; если в базе что-то есть, сначала убедитесь, что это не помешает
(уникальные индексы честно упадут, а не перезапишут).
"""

from __future__ import annotations

import argparse
import asyncio
import json
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "src"))

from sqlalchemy import insert  # noqa: E402
from sqlalchemy.ext.asyncio import create_async_engine  # noqa: E402

from invora.db.models import Base  # noqa: E402


def _coerce(table, row: dict) -> dict:  # noqa: ANN001
    """Привести значения к типам колонок.

    ЗАЧЕМ. Дамп пишется в JSON, а JSON не знает ни дат, ни Decimal: всё это
    сохраняется строками. При вставке драйвер ждёт объект своего типа,
    и восстановление падало с `'str' object has no attribute 'tzinfo'` —
    то есть копия была, а развернуть её было нельзя. Нашлось это проверкой
    «дамп → новая база», а не на живом сервисе.
    """
    from datetime import date, datetime
    from decimal import Decimal

    result = dict(row)
    for column in table.columns:
        value = result.get(column.name)
        if value is None or isinstance(value, (int, float, bool)):
            continue
        # Тип берём через python_type, а не через isinstance(column.type, ...):
        # в моделях даты объявлены своим типом-обёрткой, и проверка по классу
        # DateTime её не узнавала — падение оставалось.
        try:
            python_type = column.type.python_type
        except NotImplementedError:
            continue
        if isinstance(value, str):
            if python_type is datetime:
                result[column.name] = datetime.fromisoformat(value)
            elif python_type is date:
                result[column.name] = date.fromisoformat(value[:10])
            elif python_type is Decimal:
                result[column.name] = Decimal(value)
            elif python_type is bool:
                result[column.name] = value.strip().lower() in {"1", "true", "t"}
    return result


async def restore(path: pathlib.Path, dsn: str) -> dict[str, int]:
    """Вставить строки из дампа. Возвращает счётчики по таблицам."""
    data = json.loads(path.read_text(encoding="utf-8"))
    engine = create_async_engine(dsn)
    counts: dict[str, int] = {}
    try:
        async with engine.begin() as conn:
            for table in Base.metadata.sorted_tables:
                rows = data.get(table.name) or []
                if not rows:
                    counts[table.name] = 0
                    continue
                await conn.execute(insert(table), [_coerce(table, row) for row in rows])
                counts[table.name] = len(rows)
    finally:
        await engine.dispose()
    return counts


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("dump", type=pathlib.Path, help="путь к dump.json")
    parser.add_argument(
        "--dsn",
        default="",
        help="строка подключения; по умолчанию INVORA_DATABASE_URL",
    )
    args = parser.parse_args(argv)

    import os

    dsn = args.dsn or os.environ.get("INVORA_DATABASE_URL", "")
    if not dsn:
        print("не задан --dsn и нет INVORA_DATABASE_URL", file=sys.stderr)
        return 2
    if not args.dump.is_file():
        print(f"нет файла дампа: {args.dump}", file=sys.stderr)
        return 2

    counts = asyncio.run(restore(args.dump, dsn))
    total = sum(counts.values())
    for name, count in counts.items():
        if count:
            print(f"  {name}: {count}")
    print(f"восстановлено строк: {total}")
    return 0 if total else 1


if __name__ == "__main__":
    raise SystemExit(main())
