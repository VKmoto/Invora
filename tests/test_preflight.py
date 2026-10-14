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
    """Полная рабочая конфигурация: к ней и предъявляется требование «чисто».

    Владельцы сервиса здесь не для галочки: без них в проде некому открыть
    пульт, а это уже неполная настройка, а не «чистая».
    """
    base = {
        "secret_key": VALID_SECRET,
        "telegram_bot_token": "123:ABC",
        "database_url": "postgresql+asyncpg://u:p@host:5432/invora",
        "env": "production",
        "admin_telegram_ids": [1592465430],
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


class TestNetworkConfiguration:
    """Настройки сетей: включена, но принимать нечего — это ошибка.

    Кошелёк такой сети доступен в интерфейсе, клиент может по нему заплатить,
    а искать платёж негде: неизвестно, какой токен считать оплатой. Наружу
    это выглядит как «оплатил, а товар не пришёл».
    """

    def test_network_without_assets_is_an_error(self, monkeypatch) -> None:
        import invora.core.preflight as preflight

        monkeypatch.setattr(preflight, "assets_for_network", lambda network: [])
        settings = Settings(
            secret_key=SecretBox.generate_key(), tron_rpc_urls=["https://tron.test"]
        )
        issues = preflight.collect_issues(settings)
        found = [i for i in issues if i.code == "network_without_asset"]
        assert found, "включённая сеть без актива не замечена"
        assert found[0].level is Level.ERROR

    def test_network_with_assets_is_fine(self) -> None:
        settings = Settings(
            secret_key=SecretBox.generate_key(), tron_rpc_urls=["https://tron.test"]
        )
        codes = {issue.code for issue in collect_issues(settings)}
        assert "network_without_asset" not in codes

    def test_ton_without_api_key_warns(self) -> None:
        """Без ключа TON Center лимит 1 запрос в секунду вместо 10.

        Проверено на живой сети: чтение истории упирается в ограничитель,
        запросы обрываются по таймауту, платежи находятся с опозданием.
        """
        settings = Settings(
            secret_key=SecretBox.generate_key(), ton_api_url="https://ton.test/api/v3"
        )
        found = [i for i in collect_issues(settings) if i.code == "ton_without_api_key"]
        assert found
        assert found[0].level is Level.WARNING

    def test_ton_with_api_key_is_quiet(self) -> None:
        settings = Settings(
            secret_key=SecretBox.generate_key(),
            ton_api_url="https://ton.test/api/v3",
            ton_api_key="test-key",
        )
        codes = {issue.code for issue in collect_issues(settings)}
        assert "ton_without_api_key" not in codes

    def test_solana_counts_as_a_network(self) -> None:
        """Solana включена — значит жалоба «сетей нет» неуместна."""
        settings = Settings(
            secret_key=SecretBox.generate_key(),
            tron_rpc_urls=[],
            solana_rpc_urls=["https://solana.test"],
        )
        codes = {issue.code for issue in collect_issues(settings)}
        assert "no_networks" not in codes

    def test_ton_counts_as_a_network(self) -> None:
        settings = Settings(
            secret_key=SecretBox.generate_key(),
            tron_rpc_urls=[],
            ton_api_url="https://ton.test/api/v3",
            ton_api_key="test-key",
        )
        codes = {issue.code for issue in collect_issues(settings)}
        assert "no_networks" not in codes


    def test_missing_admin_ids_warn(self) -> None:
        """Без списка владельцев пульт недоступен никому.

        Это не поломка сервиса, но и не норма: посмотреть мерчантов
        и приостановить нарушителя будет нечем.
        """
        settings = Settings(
            secret_key=SecretBox.generate_key(),
            telegram_bot_token="123456789:AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA",
            admin_telegram_ids=[],
        )
        found = [i for i in collect_issues(settings) if i.code == "no_admin"]
        assert found
        assert found[0].level is Level.WARNING

    def test_admin_warning_needs_a_running_bot(self) -> None:
        """Без токена бота предупреждать не о чем: бот не запустится."""
        settings = Settings(secret_key=SecretBox.generate_key(), admin_telegram_ids=[])
        codes = {issue.code for issue in collect_issues(settings)}
        assert "no_admin" not in codes

    def test_admin_ids_present_is_quiet(self) -> None:
        settings = Settings(
            secret_key=SecretBox.generate_key(),
            telegram_bot_token="123456789:AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA",
            admin_telegram_ids=[1592465430],
        )
        codes = {issue.code for issue in collect_issues(settings)}
        assert "no_admin" not in codes


class TestHelpers:
    def test_format_includes_codes(self) -> None:
        issues = collect_issues(make(secret_key=""))
        text = format_issues(issues)
        assert "secret_key_missing" in text

    @pytest.mark.parametrize("field", ["tron_rpc_urls"])
    def test_empty_rpc_list_disables_network(self, field: str) -> None:
        settings = Settings(secret_key=VALID_SECRET, **{field: []})
        assert settings.tron_rpc_urls == []
