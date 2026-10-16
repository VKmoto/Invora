"""Роли должны хотя бы запускаться.

ЭТОТ ФАЙЛ ПОЯВИЛСЯ ПОСЛЕ ЖИВОЙ АВАРИИ. В `workers.main.run()` вызывалась
функция, которую забыли импортировать. Проверки этого не видели: они вызывают
отдельные функции, а точка входа роли исполняется только на сервере. Снаружи
это выглядело так: приложение поднялось, API отвечает, бот работает, а воркер
падает и перезапускается каждые три секунды — то есть платежи никто не ищет.

Поэтому здесь роли именно ЗАПУСКАЮТСЯ: точка входа воркеров целиком (с пустым
планом вместо одиннадцати циклов), сборка бота и импорт всех модулей пакета.
Дешевле этого способа поймать опечатку в пути запуска нет.
"""

from __future__ import annotations

import asyncio
import importlib
import pkgutil
from pathlib import Path

import pytest

from invora.core.config import Settings
from invora.core.security import SecretBox


class TestAllModulesImport:
    def test_every_module_imports(self) -> None:
        """Ошибка на уровне модуля не должна ждать первого запроса."""
        import invora

        failed: list[str] = []
        for found in pkgutil.walk_packages(invora.__path__, prefix="invora."):
            try:
                importlib.import_module(found.name)
            except Exception as exc:  # noqa: BLE001 — важен сам факт
                failed.append(f"{found.name}: {type(exc).__name__}: {exc}")

        assert failed == [], "модули не импортируются: " + "; ".join(failed)


class TestWorkerRoleStartup:
    async def test_run_starts_and_stops(self, monkeypatch) -> None:  # noqa: ANN001
        """Точка входа воркеров исполняется целиком, хотя бы на миг.

        План подменяется одним пустым циклом: проверяется не работа матчинга
        (она проверена отдельно), а то, что роль вообще поднимается.
        """
        from invora.workers import main as workers

        started: list[str] = []

        async def empty_action() -> None:
            started.append("вызван")

        monkeypatch.setattr(
            workers, "build_plan", lambda settings, factory: [("пустой", 0.01, empty_action)]
        )

        async def no_warning(session_factory, networks) -> list[str]:  # noqa: ANN001, ARG001
            return []

        monkeypatch.setattr(workers, "warn_about_unread_networks", no_warning)
        monkeypatch.setattr(workers, "_install_signal_handlers", lambda stop: None)

        settings = Settings(
            secret_key=SecretBox.generate_key(),
            database_url="sqlite+aiosqlite:///./.dev/tmp/roles-smoke.db",
        )
        task = asyncio.create_task(workers.run(settings))
        await asyncio.sleep(0.2)
        task.cancel()
        # Отмена внутри роли обрабатывается намеренно: она останавливает циклы
        # и закрывает соединения. Наружу исключения не летит — и это тоже
        # проверяется: роль обязана останавливаться чисто.
        await task

        assert started, "цикл воркеров не запустился"


class TestBotRoleStartup:
    def test_dispatcher_and_bot_are_built(self, session_factory) -> None:
        """Сборка бота: путь запуска не должен падать на опечатке."""
        from aiogram import Router

        from invora.bot.app import build_bot, build_dispatcher, check_settings

        settings = Settings(
            secret_key=SecretBox.generate_key(),
            telegram_bot_token="123456:TEST-TOKEN",
            admin_telegram_ids=[777],
        )

        assert check_settings(settings) == []
        # Свой пустой роутер: общий собирается один раз на процесс, и вторая
        # сборка заняла бы уже подключённые модульные роутеры.
        dispatcher = build_dispatcher(
            settings,
            session_factory,
            SecretBox(settings.secret_key),
            router=Router(name="проверка"),
        )
        # Журналирование апдейтов стоит первым: иначе начало работы не попадёт
        # в журнал, и зависший апдейт снова будет неотличим от тишины.
        assert dispatcher.update.outer_middleware  # noqa: SIM300 — проверка наличия
        assert dispatcher.errors.handlers, "падение обработчика останется молчаливым"
        bot = build_bot(settings)
        assert bot.token == "123456:TEST-TOKEN"

    def test_no_bot_token_means_a_clear_refusal(self) -> None:
        """Без токена бот обязан не запускаться, а не падать непонятно где."""
        from invora.bot.app import check_settings

        problems = check_settings(Settings(secret_key=SecretBox.generate_key()))

        assert problems, "пустой токен не признан проблемой"


def test_project_layout_is_importable_from_source() -> None:
    """`src` в пути: иначе роли не запустятся на хостинге."""
    import invora

    assert Path(invora.__file__).name == "__init__.py"
