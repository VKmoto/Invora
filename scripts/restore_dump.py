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
    """Привести значения к типам, понятным моделям.

    ЗАЧЕМ. В JSON нет дат: дамп пишет их строками, а модель принимает только
    `datetime` — обёртка дат обращается к `tzinfo` и падает на строке. Первые
    две попытки приводить «по типу колонки» не сработали: даты объявлены
    типом-обёрткой, и проверки класса его не узнавали. Поэтому решаем по
    ВИДУ значения: ISO-подобная строка — это дата, и её надо разобрать.
    Вид значения надёжнее, чем догадки о классе колонки.
    """
    from datetime import date, datetime
    from decimal import Decimal

    result = dict(row)
    for name, value in result.items():
        if not isinstance(value, str):
            continue
        text = value.strip()
        # Дата или дата-время: «2026-10-18T02:00:00+00:00» или «2026-10-18».
        if len(text) >= 19 and text[4] == "-" and text[10] in "T ":
            try:
                result[name] = datetime.fromisoformat(text)
                continue
            except ValueError:
                pass
        elif len(text) == 10 and text[4] == "-" and text[7] == "-":
            try:
                result[name] = date.fromisoformat(text)
                continue
            except ValueError:
                pass
        # Число, которое в модели объявлено Decimal: строка «123.4500».
        if text and (text[0] in "-0123456789") and any(ch in text for ch in ".eE"):
            try:
                result[name] = Decimal(text)
            except Exception:  # noqa: BLE001 — оставляем строкой
                pass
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
