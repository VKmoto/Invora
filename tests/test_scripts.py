"""Тесты вспомогательных скриптов.

Скрипты не покрыты основным набором, но у них есть свойства, ошибка в которых
дорого стоит: маскировка пароля в выводе и нормализация URL перед подключением.
Пароль, попавший в лог или в переписку, — это утечка.
"""

from __future__ import annotations

import pytest

from scripts.check_database import (
    describe_url,
    normalize_url,
)
from scripts.inspect_indexes import CRITICAL, dialect_of

from invora.core.config import Settings

SECRET = "not-a-real-password"
HOST = "db.example.tech"
DSN = f"postgresql://invora_user:{SECRET}@{HOST}:5432/invora"
#: Пример с заведомо ненастоящим хостом: сканер секретов в тестах упаковки
#: считает подозрительным DSN с паролем на реалистичном хосте, и это правильно.
OTHER_DSN = f"postgres://invora_user:{SECRET}@{HOST}:5432/invora"


class TestNormalizeUrl:
    @pytest.mark.parametrize(
        ("raw", "expected"),
        [
            (DSN, f"postgresql+asyncpg://invora_user:{SECRET}@{HOST}:5432/invora"),
            (
                OTHER_DSN,
                f"postgresql+asyncpg://invora_user:{SECRET}@{HOST}:5432/invora",
            ),
            ("sqlite:///./.dev/x.db", "sqlite+aiosqlite:///./.dev/x.db"),
        ],
    )
    def test_adds_async_driver(self, raw: str, expected: str) -> None:
        assert normalize_url(raw) == expected

    def test_already_async_url_untouched(self) -> None:
        url = f"postgresql+asyncpg://invora_user:{SECRET}@{HOST}:5432/invora"
        assert normalize_url(url) == url

    def test_unknown_scheme_untouched(self) -> None:
        assert normalize_url("mysql://u@h/d") == "mysql://u@h/d"


class TestDescribeUrl:
    def test_password_is_masked(self) -> None:
        """Пароль не должен попадать в логи и в переписку."""
        described = describe_url(DSN)
        assert SECRET not in described
        assert "***" in described
        assert "invora_user" in described  # пользователь виден
        assert HOST in described

    def test_url_without_credentials_untouched(self) -> None:
        url = "sqlite+aiosqlite:///./.dev/x.db"
        assert describe_url(url) == url

    def test_host_only_url_untouched(self) -> None:
        assert describe_url("postgresql://host/db") == "postgresql://host/db"


class TestDialectDetection:
    @pytest.mark.parametrize(
        ("url", "expected"),
        [
            (f"postgresql+asyncpg://invora_user:{SECRET}@{HOST}/d", "postgresql"),
            (f"postgresql://invora_user:{SECRET}@{HOST}/d", "postgresql"),
            ("sqlite+aiosqlite:///:memory:", "sqlite"),
        ],
    )
    def test_dialect(self, url: str, expected: str) -> None:
        assert dialect_of(url) == expected


class TestSmokeTestGuard:
    """Сквозная проверка конвейера не должна запускаться на проде.

    Она создаёт временного мерчанта, откатывает курсор цепи и поднимает
    локальный приёмник. В проде это означало бы перечитывание блоков чужим
    воркером и правку боевых данных.
    """

    def test_refuses_in_production(self) -> None:
        from scripts.smoke_test import production_refusal

        settings = Settings(
            secret_key="x" * 44,
            env="production",
            database_url="postgresql+asyncpg://u:p@db.example.tech:5432/db",
        )
        refusal = production_refusal(settings)
        assert refusal is not None
        assert "production" in refusal

    def test_allows_local_and_staging(self) -> None:
        from scripts.smoke_test import production_refusal

        for env in ("local", "staging"):
            settings = Settings(secret_key="x" * 44, env=env)
            assert production_refusal(settings) is None, env


class TestCriticalIndexes:
    def test_list_covers_correctness_not_speed(self) -> None:
        """В списке — индексы, без которых ломается смысл, а не быстродействие."""
        assert "uq_invoice_active_amount" in CRITICAL
        assert "uq_invoice_idempotency" in CRITICAL
        assert "uq_webhook_dedup" in CRITICAL
        assert "uq_notification_dedup" in CRITICAL

    def test_no_performance_only_indexes(self) -> None:
        # ix_webhook_due стоит в списке не ради скорости: без него выборка
        # очереди вырождается в полный скан, но корректность сохраняется.
        # Поэтому он единственный «не уникальный» в списке.
        non_unique = {name for name in CRITICAL if not name.startswith("uq_")}
        assert non_unique == {"ix_webhook_due"}
