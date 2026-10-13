"""Окружение Alembic.

DSN берётся из настроек приложения, а не из alembic.ini: пароль к БД не должен
попадать в репозиторий. Движок асинхронный — миграции накатываются через
`connection.run_sync`, как того требует SQLAlchemy 2.0.
"""

from __future__ import annotations

import asyncio
from logging.config import fileConfig

from alembic import context
from sqlalchemy import pool
from sqlalchemy.engine import Connection
from sqlalchemy.ext.asyncio import async_engine_from_config

from invora.core.config import get_settings
from invora.db.models import Base, RawAmount, UtcDateTime

config = context.config
if config.config_file_name is not None:
    # disable_existing_loggers=False обязателен: по умолчанию fileConfig
    # выключает все уже созданные логгеры, и после прогона миграций приложение
    # замолкает целиком — включая логи о платежах. В тестах это ломало захват
    # логов, а в проде означало бы тишину в самый нужный момент.
    fileConfig(config.config_file_name, disable_existing_loggers=False)

config.set_main_option("sqlalchemy.url", get_settings().database_url)
target_metadata = Base.metadata


def render_item(type_: str, obj: object, autogen_context) -> str | bool:
    """Рендерить собственные типы самодостаточно.

    Без этого Alembic пишет ссылку на класс из приложения и добавляет его
    аргументы (`invora.db.models.RawAmount(precision=38, scale=0)`). Миграция
    обязана оставаться рабочей после переименования классов в моделях, поэтому
    типы разворачиваются в выражения на месте.

    Вариант для SQLite здесь не украшение: `NUMERIC` в SQLite имеет числовую
    близость и перевёл бы 10^19 в REAL, потеряв точность.
    """
    if not isinstance(obj, (RawAmount, UtcDateTime)):
        return False
    autogen_context.imports.add("import sqlalchemy as sa")
    if isinstance(obj, RawAmount):
        return "sa.Numeric(38, 0).with_variant(sa.String(64), 'sqlite')"
    return "sa.DateTime(timezone=True)"


def run_migrations_offline() -> None:
    context.configure(
        url=config.get_main_option("sqlalchemy.url"),
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        compare_type=True,
        render_item=render_item,
        # Иначе SQLite не увидит частичные индексы и Alembic будет
        # предлагать их пересоздать на каждом прогоне.
        render_as_batch=True,
    )
    with context.begin_transaction():
        context.run_migrations()


def do_run_migrations(connection: Connection) -> None:
    context.configure(
        connection=connection,
        target_metadata=target_metadata,
        compare_type=True,
        render_item=render_item,
        render_as_batch=True,
    )
    with context.begin_transaction():
        context.run_migrations()


async def run_async_migrations() -> None:
    connectable = async_engine_from_config(
        config.get_section(config.config_ini_section, {}),
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
    )
    async with connectable.connect() as connection:
        await connection.run_sync(do_run_migrations)
    await connectable.dispose()


def run_migrations_online() -> None:
    asyncio.run(run_async_migrations())


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
