"""Сессии БД. Прод — PostgreSQL, локально и в тестах — SQLite."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.pool import StaticPool

from invora.core.config import get_settings
from invora.db.models import Base


def build_engine(url: str | None = None, *, echo: bool = False) -> AsyncEngine:
    """Создать движок с учётом особенностей SQLite.

    Для in-memory SQLite обязателен StaticPool: иначе каждое соединение получает
    собственную пустую базу, и тесты молча проверяют ничего.
    """
    resolved = url or get_settings().database_url
    kwargs: dict = {"echo": echo, "future": True}
    if resolved.startswith("sqlite"):
        kwargs["connect_args"] = {"check_same_thread": False}
        if ":memory:" in resolved or resolved.endswith("mode=memory"):
            kwargs["poolclass"] = StaticPool
    return create_async_engine(resolved, **kwargs)


def build_session_factory(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)


async def init_models(engine: AsyncEngine) -> None:
    """Создать схему напрямую из моделей.

    Только для локальной разработки и тестов. В проде схема накатывается
    Alembic-миграциями — create_all не умеет менять существующие таблицы.
    """
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)


async def drop_models(engine: AsyncEngine) -> None:
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.drop_all)


@asynccontextmanager
async def session_scope(
    factory: async_sessionmaker[AsyncSession],
) -> AsyncIterator[AsyncSession]:
    """Транзакционная область: commit при успехе, rollback при ошибке."""
    async with factory() as session:
        try:
            yield session
            await session.commit()
        except Exception:
            await session.rollback()
            raise
