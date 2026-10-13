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
    "aiogram": "Telegram-бот",
    "cryptography": "шифрование секретов и подпись вебхуков",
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
    missing += report("Development", DEV)
    print()
    if missing:
        print("Установить:")
        print(f'  python -m pip install -e ".[dev]"')
        print()
        print("Если pip висит — сеть закрыта песочницей: выполни команду")
        print("в обычном терминале вне агента.")
        return 1
    print("Все зависимости на месте.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
