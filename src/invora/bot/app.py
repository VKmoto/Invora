"""Точка входа Telegram-бота.

Бот работает длинным опросом (long polling), а не вебхуком: это не требует
публичного адреса и работает за NAT, что важно на дешёвом хостинге.

Запуск без ключа шифрования или токена бота запрещён: «полуработающий»
платёжный сервис опаснее неработающего — владелец думает, что всё настроено.
"""

from __future__ import annotations

import asyncio
import logging

from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.fsm.storage.memory import MemoryStorage
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from invora.bot.handlers import build_router
from invora.bot.middlewares import DbSessionMiddleware, MerchantMiddleware
from invora.core.config import Settings, get_settings
from invora.core.preflight import Level, collect_issues, errors
from invora.core.security import SecretBox
from invora.db.session import build_engine, build_session_factory, init_models

logger = logging.getLogger(__name__)


def build_dispatcher(
    settings: Settings,
    session_factory: async_sessionmaker[AsyncSession],
    secret_box: SecretBox,
) -> Dispatcher:
    """Собрать диспетчер.

    `settings` и `secret_box` уходят в `workflow_data` — они одинаковы для
    всех апдейтов и не должны вычисляться в каждом обработчике.
    """
    dispatcher = Dispatcher(
        storage=MemoryStorage(),
        settings=settings,
        secret_box=secret_box,
    )
    # Порядок важен: сессия нужна всем последующим middleware и обработчикам.
    dispatcher.update.outer_middleware(DbSessionMiddleware(session_factory))
    dispatcher.update.outer_middleware(MerchantMiddleware())
    dispatcher.include_router(build_router())
    return dispatcher


def check_settings(settings: Settings) -> list[str]:
    """Ошибки конфигурации, при которых бот обязан не запуститься.

    Возвращает только ошибки: предупреждения не мешают работе и печатаются
    отдельно, чтобы не пугать владельца зря.
    """
    issues = errors(collect_issues(settings, needs_telegram=True))
    return [issue.message for issue in issues]


async def run(settings: Settings) -> None:
    engine = build_engine(settings.database_url)
    if settings.is_sqlite:
        # Локально схему удобно иметь сразу. В проде — только Alembic.
        await init_models(engine)
    session_factory = build_session_factory(engine)

    bot = Bot(
        token=settings.telegram_bot_token,
        default=DefaultBotProperties(parse_mode=ParseMode.HTML),
    )
    dispatcher = build_dispatcher(settings, session_factory, SecretBox(settings.secret_key))

    try:
        me = await bot.get_me()
        logger.info("бот @%s запущен (окружение %s)", me.username, settings.env)
        # Сбрасываем накопившиеся апдейты: старые кнопки после рестарта
        # всё равно не соответствуют текущему состоянию диалогов.
        await bot.delete_webhook(drop_pending_updates=True)
        await dispatcher.start_polling(bot)
    finally:
        await bot.session.close()
        await engine.dispose()
        logger.info("бот остановлен")


def main() -> None:
    settings = get_settings()
    logging.basicConfig(
        level=getattr(logging, settings.log_level.upper(), logging.INFO),
        format="%(asctime)s %(levelname)-7s %(name)s: %(message)s",
    )

    problems = check_settings(settings)
    if problems:
        for problem in problems:
            logger.error("настройка не готова: %s", problem)
        raise SystemExit(2)

    for issue in collect_issues(settings, needs_telegram=True):
        if issue.level is Level.WARNING:
            logger.warning("%s", issue.message)

    try:
        asyncio.run(run(settings))
    except KeyboardInterrupt:
        logger.info("остановка по Ctrl+C")


if __name__ == "__main__":
    main()
