"""Тесты проверки конфигурации.

Смысл проверок — поймать опасные сочетания настроек до первого платежа.
Два случая стоят особенно дорого: production на тестовой сети (товар выдан,
денег нет) и production на SQLite (суммы 18-значных активов теряют точность,
а очередь вебхуков начинает дублировать доставки).
"""

from __future__ import annotations

import pytest

from invora.core.config import Settings
from invora.core.preflight import Level, collect_issues, errors, format_issues
from invora.core.security import SecretBox

VALID_SECRET = SecretBox.generate_key()


def codes(issues) -> set[str]:
    return {issue.code for issue in issues}


def make(**overrides) -> Settings:
    base = {
        "secret_key": VALID_SECRET,
        "telegram_bot_token": "123:ABC",
        "database_url": "postgresql+asyncpg://u:p@host:5432/invora",
        "env": "production",
    }
    base.update(overrides)
    return Settings(**base)


class TestCleanConfiguration:
    def test_production_mainnet_postgres_is_clean(self) -> None:
        assert collect_issues(make(), needs_telegram=True) == []

    def test_local_sqlite_is_clean(self) -> None:
        settings = Settings(
            secret_key=VALID_SECRET,
            database_url="sqlite+aiosqlite:///./.dev/invora.db",
        )
        assert collect_issues(settings) == []


class TestSecretKey:
    def test_missing_secret_is_error(self) -> None:
        issues = collect_issues(make(secret_key=""), needs_telegram=True)
        assert "secret_key_missing" in codes(issues)
        assert errors(issues)

    def test_invalid_secret_is_error(self) -> None:
        issues = collect_issues(make(secret_key="не-fernet-ключ"))
        assert "secret_key_invalid" in codes(issues)
        assert any("непригоден" in issue.message for issue in issues)

    def test_telegram_token_only_required_when_asked(self) -> None:
        settings = make(telegram_bot_token="")
        assert "bot_token_missing" not in codes(collect_issues(settings))
        assert "bot_token_missing" in codes(
            collect_issues(settings, needs_telegram=True)
        )


class TestDangerousCombinations:
    def test_production_on_testnet_is_error(self) -> None:
        """Платежи уйдут туда, где нет настоящих денег."""
        issues = collect_issues(make(tron_network="nile", tron_test_token_contract="T" * 34))
        assert "production_on_testnet" in codes(issues)
        assert any("настоящих денег" in issue.message for issue in issues)

    def test_production_on_sqlite_is_error(self) -> None:
        issues = collect_issues(
            make(database_url="sqlite+aiosqlite:///./.dev/invora.db")
        )
        assert "production_on_sqlite" in codes(issues)
        assert errors(issues)

    def test_local_on_testnet_is_not_an_error(self) -> None:
        """Тестировать на тестнете локально — нормально и правильно."""
        settings = Settings(
            env="local",
            secret_key=VALID_SECRET,
            tron_network="nile",
            tron_test_token_contract="T" * 34,
        )
        assert errors(collect_issues(settings)) == []


class TestWarnings:
    def test_no_networks_warns(self) -> None:
        issues = collect_issues(
            Settings(secret_key=VALID_SECRET, tron_rpc_urls=[], bsc_rpc_urls=[])
        )
        assert "no_networks" in codes(issues)
        assert all(issue.level is Level.WARNING for issue in issues)

    def test_testnet_without_token_warns(self) -> None:
        settings = Settings(
            secret_key=VALID_SECRET,
            tron_network="nile",
            tron_rpc_urls=["https://nile.trongrid.io"],
        )
        issues = collect_issues(settings)
        assert "test_token_missing" in codes(issues)
        assert any("docs/TESTNET.md" in issue.message for issue in issues)

    def test_warnings_are_not_errors(self) -> None:
        settings = Settings(
            secret_key=VALID_SECRET,
            tron_network="nile",
            tron_rpc_urls=["https://nile.trongrid.io"],
        )
        issues = collect_issues(settings)
        assert issues
        assert errors(issues) == []


class TestHelpers:
    def test_format_includes_codes(self) -> None:
        issues = collect_issues(make(secret_key=""))
        text = format_issues(issues)
        assert "secret_key_missing" in text

    @pytest.mark.parametrize("field", ["tron_rpc_urls"])
    def test_empty_rpc_list_disables_network(self, field: str) -> None:
        settings = Settings(secret_key=VALID_SECRET, **{field: []})
        assert settings.tron_rpc_urls == []
