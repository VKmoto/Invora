"""Проверка DDL, который выдаёт миграция на разных диалектах.

Это единственная проверка, которая смотрит на **PostgreSQL** без подключения
к базе: Alembic умеет печатать SQL вместо выполнения. Важность высокая —
все прочие тесты идут на SQLite, поэтому ошибка «на проде колонка другого типа»
иначе не была бы видна до первого платежа.

Главное, что здесь проверяется: деньги на PostgreSQL получают `NUMERIC(38,0)`,
а не `BIGINT` и не `VARCHAR`. Без этого 10 BSC-USD (10^19) не влезли бы.
"""

from __future__ import annotations

import contextlib
import io
import logging
import pathlib
import re

import pytest
from alembic import command
from alembic.config import Config

from invora.core.config import get_settings

ROOT_PARENT = pathlib.Path(__file__).resolve().parents[1]


@pytest.fixture(autouse=True)
def restore_logging():
    """Вернуть состояние логирования после прогона Alembic.

    `fileConfig` в `alembic/env.py` перенастраивает корневой логгер и его
    обработчики, а это влияет на весь остальной прогон тестов.
    """
    root = logging.getLogger()
    handlers = root.handlers[:]
    level = root.level
    disabled = {
        name: logger.disabled
        for name, logger in logging.Logger.manager.loggerDict.items()
        if isinstance(logger, logging.Logger)
    }
    yield
    root.handlers[:] = handlers
    root.setLevel(level)
    for name, was_disabled in disabled.items():
        logger = logging.Logger.manager.loggerDict.get(name)
        if isinstance(logger, logging.Logger):
            logger.disabled = was_disabled

POSTGRES_URL = "postgresql+asyncpg://user:pass@localhost:5432/invora"
SQLITE_URL = "sqlite+aiosqlite:///./.dev/ddl-check.db"


def render_ddl(monkeypatch, url: str) -> str:
    """Отрендерить SQL миграции, не подключаясь к базе."""
    monkeypatch.setenv("INVORA_DATABASE_URL", url)
    # env.py читает настройки, а они кешированы: без сброса кеша
    # отрендерился бы диалект из предыдущего вызова.
    get_settings.cache_clear()

    config = Config(str(ROOT_PARENT / "alembic.ini"))
    config.set_main_option("script_location", str(ROOT_PARENT / "alembic"))
    config.set_main_option("prepend_sys_path", str(ROOT_PARENT / "src"))

    buffer = io.StringIO()
    with contextlib.redirect_stdout(buffer):
        command.upgrade(config, "head", sql=True)
    get_settings.cache_clear()
    return buffer.getvalue()


def column_definitions(ddl: str, column: str) -> list[str]:
    """Строки определения колонки внутри CREATE TABLE.

    Индексы тоже упоминают имена колонок, но без типа, поэтому отбираются
    только строки, начинающиеся с имени колонки.
    """
    pattern = re.compile(rf'^\s*"?{re.escape(column)}"?\s+\S')
    return [line for line in ddl.splitlines() if pattern.match(line)]


@pytest.fixture
def postgres_ddl(monkeypatch) -> str:
    return render_ddl(monkeypatch, POSTGRES_URL)


@pytest.fixture
def sqlite_ddl(monkeypatch) -> str:
    return render_ddl(monkeypatch, SQLITE_URL)


class TestPostgresDdl:
    def test_money_columns_are_numeric(self, postgres_ddl: str) -> None:
        """BIGINT не вмещает 10^19 — именно на этом ломались бы BSC-платежи."""
        assert "NUMERIC(38, 0)" in postgres_ddl

    def test_money_columns_are_not_bigint(self, postgres_ddl: str) -> None:
        for column in ("amount_raw", "received_raw", "overpaid_raw", "amount_minor"):
            assert f"'{column}', BIGINT" not in postgres_ddl

    def test_money_columns_are_not_text(self, postgres_ddl: str) -> None:
        """Строковое хранение — вынужденная мера для SQLite, не для Postgres.

        Проверяются именно определения денежных колонок: `VARCHAR(64)` в схеме
        есть и законно — у `key_hash` и `label`.
        """
        money_columns = (
            "amount_raw",
            "amount_base_raw",
            "amount_fiat",
            "received_raw",
            "overpaid_raw",
            "amount_minor",
        )
        for column in money_columns:
            definitions = column_definitions(postgres_ddl, column)
            assert definitions, f"колонка {column} не найдена в DDL"
            for line in definitions:
                assert "NUMERIC(38, 0)" in line, f"{column}: {line.strip()}"
                assert "VARCHAR" not in line, f"{column}: {line.strip()}"
                assert "BIGINT" not in line, f"{column}: {line.strip()}"

    def test_idempotency_index_is_partial(self, postgres_ddl: str) -> None:
        assert "uq_invoice_active_amount" in postgres_ddl
        assert "uq_invoice_idempotency" in postgres_ddl
        assert "uq_webhook_dedup" in postgres_ddl
        assert "uq_notification_dedup" in postgres_ddl

    def test_comment_column_exists_on_both_dialects(
        self, postgres_ddl: str, sqlite_ddl: str
    ) -> None:
        """Комментарий к переводу должен появиться в обеих ветках DDL.

        Проверяется отдельно, потому что миграция добавления колонки — это
        ровно тот случай, когда на SQLite всё работает, а на PostgreSQL
        колонки нет: тесты идут на SQLite и разницы не заметили бы.
        """
        for name, ddl in (("postgres", postgres_ddl), ("sqlite", sqlite_ddl)):
            assert "comment" in ddl, f"{name}: колонки comment нет в DDL"
            assert re.search(
                r"comment\s+VARCHAR\(256\)", ddl, re.IGNORECASE
            ), f"{name}: comment объявлен не как VARCHAR(256)"

    def test_invoice_source_column_exists_on_both_dialects(
        self, postgres_ddl: str, sqlite_ddl: str
    ) -> None:
        """Источник счёта — тоже добавленная колонка, и тоже в обеих ветках.

        Проверяется по той же причине, что и комментарий к переводу: миграция
        добавления колонки — ровно тот случай, когда на SQLite всё работает,
        а на PostgreSQL колонки нет, и тесты этого не замечают.
        """
        for name, ddl in (("postgres", postgres_ddl), ("sqlite", sqlite_ddl)):
            assert re.search(
                r"source\s+VARCHAR\(16\)", ddl, re.IGNORECASE
            ), f"{name}: колонки source нет в DDL"

    def test_all_tables_present(self, postgres_ddl: str) -> None:
        for table in (
            "merchants",
            "api_keys",
            "wallets",
            "invoices",
            "transactions",
            "unmatched_transfers",
            "webhook_deliveries",
            "chain_cursors",
            "stars_payments",
            "merchant_notifications",
        ):
            assert f"CREATE TABLE {table}" in postgres_ddl

    def test_timestamps_are_timezone_aware(self, postgres_ddl: str) -> None:
        assert "TIMESTAMP WITH TIME ZONE" in postgres_ddl


class TestSqliteDdl:
    def test_money_columns_are_text(self, sqlite_ddl: str) -> None:
        """SQLite знает только 64-битные целые: NUMERIC перевёл бы 10^19 в REAL."""
        assert "VARCHAR(64)" in sqlite_ddl
        assert "NUMERIC(38, 0)" not in sqlite_ddl

    def test_partial_indexes_use_lowercase_values(self, sqlite_ddl: str) -> None:
        """Предикат индекса должен сравнивать значения, а не имена членов enum."""
        assert "'pending'" in sqlite_ddl
        assert "'PENDING'" not in sqlite_ddl

    def test_all_tables_present(self, sqlite_ddl: str) -> None:
        for table in ("invoices", "stars_payments", "merchant_notifications"):
            assert f"CREATE TABLE {table}" in sqlite_ddl
