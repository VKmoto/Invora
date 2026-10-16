"""Проверка настроенной базы: подключение, версия, размер, задержка.

Запускать после первого деплоя и после смены хостинга. Скрипт отвечает на три
вопроса, каждый из которых иначе выясняется уже на проде:

1. доступна ли база и та ли это база (версия, имя, пользователь);
2. насколько она далеко — сетевая задержка умножается на каждый запрос API;
3. накатаны ли миграции (сколько таблиц).

Проверка индексов вынесена в `inspect_indexes.py`: там список и разбор
частичных индексов, а здесь — связь и расстояние.

Запуск:
    python scripts/check_database.py                 # база из настроек
    python scripts/check_database.py --db "postgresql://user:pass@host:5432/db"
"""

from __future__ import annotations

import argparse
import asyncio
import statistics
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from sqlalchemy import text  # noqa: E402
from sqlalchemy.ext.asyncio import create_async_engine  # noqa: E402

#: Сколько запросов делать для оценки задержки.
ROUNDS = 20
#: Ожидаемое число таблиц после наката миграций.
#:
#: Ровно столько их в моделях (`Base.metadata.tables`) и столько создают
#: миграции: 13 в начальной плюс `watched_addresses`. Здесь стояло 13, и на
#: живой базе скрипт печатал «миграции не накатаны» при накатанных миграциях:
#: проверка, которая ошибается в спокойном состоянии, перестаёт что-либо
#: значить в тревожном.
EXPECTED_TABLES = 14


def normalize_url(url: str) -> str:
    if url.startswith("postgresql://"):
        return url.replace("postgresql://", "postgresql+asyncpg://", 1)
    if url.startswith("postgres://"):
        return url.replace("postgres://", "postgresql+asyncpg://", 1)
    if url.startswith("sqlite:///"):
        return url.replace("sqlite:///", "sqlite+aiosqlite:///", 1)
    return url


def describe_url(url: str) -> str:
    """URL без пароля: скрипт печатает своё окружение в логи и переписку."""
    if "@" not in url:
        return url
    scheme, rest = url.split("://", 1)
    credentials, host = rest.rsplit("@", 1)
    return f"{scheme}://{credentials.split(':', 1)[0]}:***@{host}"


async def attempt(url: str, *, connect_args: dict) -> bool:
    engine = create_async_engine(url, connect_args=connect_args)
    try:
        async with engine.connect() as connection:
            version = await connection.scalar(text("SHOW server_version"))
            database = await connection.scalar(text("SELECT current_database()"))
            user = await connection.scalar(text("SELECT current_user"))
            tables = await connection.scalar(
                text(
                    "SELECT count(*) FROM information_schema.tables "
                    "WHERE table_schema = current_schema() AND table_name <> 'alembic_version'"
                )
            )
            print(f"  версия сервера : {version}")
            print(f"  база           : {database}")
            print(f"  пользователь   : {user}")
            print(f"  таблиц         : {tables} (ожидается {EXPECTED_TABLES})")

            samples: list[float] = []
            for _ in range(ROUNDS):
                started = time.perf_counter()
                await connection.scalar(text("SELECT 1"))
                samples.append((time.perf_counter() - started) * 1000)
            median = statistics.median(samples)
            print(
                f"  задержка       : медиана {median:.0f} мс, "
                f"минимум {min(samples):.0f} мс, максимум {max(samples):.0f} мс"
            )

            if int(tables or 0) < EXPECTED_TABLES:
                print("  ВНИМАНИЕ: миграции не накатаны — выполните `alembic upgrade head`")

            print()
            if median < 20:
                print("Задержка в норме: приложение можно держать рядом с базой.")
            elif median < 80:
                print(
                    "Задержка заметна. Держите приложение в том же регионе, что и базу, "
                    "иначе каждый запрос API будет ждать сеть."
                )
            else:
                print(
                    "БОЛЬШАЯ задержка. Приложение и база обязаны быть в одном регионе: "
                    "при 150+ мс каждый запрос API складывается в секунды."
                )
        return True
    except Exception as exc:  # noqa: BLE001
        print(f"  не удалось: {type(exc).__name__}: {str(exc)[:400]}")
        return False
    finally:
        await engine.dispose()


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Проверить базу Invora")
    parser.add_argument(
        "--db", default=None, help="URL базы. Без него берётся INVORA_DATABASE_URL"
    )
    return parser.parse_args()


async def main() -> int:
    args = parse_args()
    if args.db:
        url = normalize_url(args.db)
    else:
        from invora.core.config import get_settings

        url = get_settings().database_url

    print(f"DSN: {describe_url(url)}")
    print(f"диалект: {url.split('://', 1)[0]}\n")

    print("[1/2] обычное подключение")
    if await attempt(url, connect_args={"timeout": 15}):
        return 0

    print("\n[2/2] подключение с ssl=require")
    if await attempt(url, connect_args={"timeout": 15, "ssl": "require"}):
        print("\nРаботает только с SSL: добавьте ?ssl=require в INVORA_DATABASE_URL")
        return 0

    print("\nПодключиться не удалось.")
    return 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
