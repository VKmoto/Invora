"""Проверка наличия зависимостей. Полезно на слабой машине и при закрытой сети.

Запуск: python scripts/check_deps.py
"""

from __future__ import annotations

import importlib.util
import sys

REQUIRED = {
    "fastapi": "REST API",
    "uvicorn": "ASGI-сервер",
    "pydantic": "валидация",
    "pydantic_settings": "конфигурация",
    "sqlalchemy": "ORM",
    "alembic": "миграции",
    "httpx": "HTTP-клиент (сети и вебхуки)",
    "cryptography": "шифрование секретов и подпись вебхуков",
}

#: Нужны только тому, кто работает над ботом: extra `bot` в pyproject.
#:
#: Отдельный список, а не общий REQUIRED, потому что совет «поставь [dev]»
#: на отсутствующем aiogram не помогал: aiogram живёт в extra `bot`, и для
#: API с воркерами он не нужен вовсе (README, «Разработка»).
BOT = {
    "aiogram": "Telegram-бот",
}

DEV = {
    "pytest": "тесты",
    "pytest_asyncio": "async-тесты",
    "aiosqlite": "SQLite для локальной разработки",
    "ruff": "линтер",
}


def report(title: str, packages: dict[str, str]) -> list[str]:
    print(f"— {title} —")
    missing: list[str] = []
    for module, purpose in packages.items():
        if importlib.util.find_spec(module):
            print(f"  OK       {module:20} {purpose}")
        else:
            print(f"  MISSING  {module:20} {purpose}")
            missing.append(module)
    return missing


def main() -> int:
    print(f"Python {sys.version.split()[0]}  ({sys.executable})\n")
    missing = report("Runtime", REQUIRED)
    bot_missing = report("Bot (нужен только боту)", BOT)
    missing += report("Development", DEV)
    print()
    if missing or bot_missing:
        print("Установить:")
        if missing:
            print('  python -m pip install -e ".[dev]"')
        if bot_missing:
            print('  python -m pip install -e ".[dev,bot]"   # для работы над ботом')
        print()
        print("Если pip висит — сеть закрыта песочницей: выполни команду")
        print("в обычном терминале вне агента.")
        return 1
    print("Все зависимости на месте.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
