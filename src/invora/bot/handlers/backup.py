"""Копия по кнопке из админ-пульта.

ЗАЧЕМ ОТДЕЛЬНЫЙ ОБРАБОТЧИК. Ежедневная копия идёт ночью, и проверить, что
механизм жив, до первой ночи нечем. Кнопка делает ровно то же, что ночной
цикл (`run_backup`), — не вторую реализацию, а тот же путь: иначе «по кнопке
работает, а ночью нет» выяснилось бы в самый неподходящий момент.

ДОСТУП. Обработчик живёт в модуле админ-пульта, а пульт открыт только
владельцам (`is_admin`), поэтому отдельной проверки здесь не нужно — она уже
стоит на входе в пульт.
"""

from __future__ import annotations

import logging

from aiogram import F, Router
from aiogram.types import CallbackQuery
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from invora.bot import ui
from invora.core.config import Settings
from invora.i18n import t
from invora.services.backup import load_state, run_backup, save_state, state_path

logger = logging.getLogger(__name__)

router = Router(name="backup")


@router.callback_query(F.data == "admin:backup")
async def make_backup(
    callback: CallbackQuery,
    session: AsyncSession,
    settings: Settings,
) -> None:
    """Собрать копию сейчас и сказать, что получилось.

    Фабрика сессий строится от текущего подключения: отдельный движок ради
    одной копии означал бы второе подключение к базе и второй набор настроек
    пула. Копия короткая, ей хватает того, что уже открыто.
    """
    if callback.message is not None:
        await ui.alert(callback, t("adm.backup_running"))

    # Движок берём по АДРЕСУ базы, а не у сессии: `session.get_bind()`
    # возвращает синхронную обёртку (`Engine`), а `async_sessionmaker` ждёт
    # `AsyncEngine` — на живой кнопке это и вылезло: «AsyncEngine expected».
    # Копия редкая, поэтому отдельный движок, который сразу закрываем,
    # дешевле, чем тащить сюда фабрику из middleware.
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

    url = session.get_bind().url
    engine = create_async_engine(url)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    path = state_path(str(getattr(settings, "backup_dir", "") or "."))

    # Файл состояния читаем ДО запуска: после него там уже новые id.
    previous = load_state(path)
    try:
        delivered, summary = await run_backup(
            factory, settings, callback.bot, previous=previous
        )
    finally:
        await engine.dispose()
    save_state(path, delivered)

    logger.info("копия по кнопке: %s", summary)
    if callback.message is not None:
        text = (
            t("adm.backup_failed", reason=summary)
            if "не " in summary
            else t("adm.backup_done", summary=summary)
        )
        await ui.say(callback.message, text)
    await callback.answer()
