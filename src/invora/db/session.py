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
    """Создать движок с учётом особенностей SQLite и удалённого PostgreSQL.

    Для in-memory SQLite обязателен StaticPool: иначе каждое соединение получает
    собственную пустую базу, и тесты молча проверяют ничего.

    Для удалённой базы включается проверка соединения перед выдачей. Это не
    украшение: управляемый PostgreSQL (тем более через пулер) закрывает
    простаивающие соединения, а воркеры спят между проходами по 15–60 секунд.
    Без проверки первый же запрос после паузы падает с «connection is closed»,
    и проход теряется — причём молча, если ошибку не заметить. Проверено на
    живой базе Amvera.

    Плюс потолки на ожидание (см. ниже): без них «сеть до базы моргнула»
    превращается в бесконечно висящий запрос, а не в ошибку.
    """
    resolved = url or get_settings().database_url
    kwargs: dict = {"echo": echo, "future": True}
    if resolved.startswith("sqlite"):
        kwargs["connect_args"] = {"check_same_thread": False}
        if ":memory:" in resolved or resolved.endswith("mode=memory"):
            kwargs["poolclass"] = StaticPool
    else:
        kwargs["pool_pre_ping"] = True
        # Страховка на случай, когда проверка не спасает: соединение рвётся
        # уже во время запроса. Тогда лучше пересоздать его заранее.
        kwargs["pool_recycle"] = 900
        # ПОТОЛКИ НА ОЖИДАНИЕ. База стоит в другом регионе (Amvera, Майами),
        # и «повисший» запрос — не гипотеза, а наблюдение: оборванный
        # TCP-сеанс операционная система держит минутами, и всё это время
        # обработчик бота не отвечает никому. Пользователь видит «бот завис»,
        # а в журнале — тишина.
        #
        # Теперь у каждого ожидания есть потолок: получение соединения из пула,
        # установка соединения и ОДНА команда. Пусть лучше запрос упадёт
        # с ошибкой: ошибка видна в журнале, а следующий запрос пойдёт
        # по новому соединению. 30 секунд на команду — с запасом: самый
        # тяжёлый наш запрос — вставка перевода в короткой транзакции.
        kwargs["pool_timeout"] = 15
        kwargs["connect_args"] = {"timeout": 15, "command_timeout": 30}
    return create_async_engine(resolved, **kwargs)


def build_session_factory(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)


def is_connection_error(exc: BaseException) -> bool:
    """Оборвалась ли СВЯЗЬ с базой, а не сломался ли сам запрос.

    Нужно, чтобы отличать аварию инфраструктуры от ошибки в коде. 23.10.2026
    управляемая база Amvera перестала отвечать, и воркер писал «упал на
    проходе» с полным стеком на каждый проход — то есть журнал выглядел как
    ошибка приложения, хотя приложение было здорово.

    SQLAlchemy заворачивает ошибки драйвера в `InterfaceError` (соединение
    разорвано) и `OperationalError` (сервер недоступен, таймаут). Настоящая
    ошибка запроса приходит как `ProgrammingError` и сюда не попадает — её
    по-прежнему надо видеть со стеком.
    """
    from sqlalchemy.exc import InterfaceError, OperationalError

    if isinstance(exc, (InterfaceError, OperationalError)):
        return True
    # Голые сетевые ошибки: драйвер мог не успеть завернуть их в своё.
    return isinstance(exc, (ConnectionError, TimeoutError, OSError))


def describe_db_error(exc: BaseException) -> str:
    """Короткое описание ошибки базы: тип и первая строка текста.

    У сетевых исключений текст часто ПУСТОЙ (`ConnectionResetError: ''`),
    и в журнале остаётся `database: ""` — без единой зацепки. Поэтому тип
    печатается всегда, а текст — если он есть.
    """
    text = str(exc).strip().splitlines()
    first = text[0] if text else ""
    name = type(exc).__name__
    return f"{name}: {first}" if first else name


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
