"""Тесты подстановки тестового токена для сети Nile.

В тестнете Tron настоящего USDT нет, поэтому контракт задаёт оператор. Смысл
тестов — убедиться, что подстановка работает только на тестовой сети и только
из конфигурации, а её отсутствие приводит к громкому отказу, а не к тихому
поиску несуществующего токена.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from invora.chains.tron import normalize_address
from invora.core.assets import (
    TRON_USDT,
    UnknownAsset,
    assets_for_network,
    get_asset,
    is_verified,
    tron_test_asset,
)
from invora.core.config import Settings
from invora.core.security import SecretBox

NILE_TOKEN = "TXFBqBbqJommqZf7BV8NNYzePh97UmJodJ"
VALID_SECRET = SecretBox.generate_key()

#: Официальный тестовый USDT в Nile. Параметры получены вызовом на цепи,
#: а разбор переводов проверен на живых блоках (scripts/verify_tron.py).
NILE_USDT = "TXYZopYRdj2D9XRtbG411XZZ3kM5VkAeBf"
ROOT = Path(__file__).resolve().parents[1]


class TestDocumentedNileToken:
    """Адрес в документации и в примере настроек должен быть одним и тем же.

    Опечатка здесь дала бы худший вид отказа: сервис работает, инвойсы
    создаются, а платежей нет — потому что сканер ищет несуществующий токен.
    """

    def test_address_is_valid_tron_address(self) -> None:
        assert normalize_address(NILE_USDT) == NILE_USDT

    def test_env_example_matches_documentation(self) -> None:
        text = (ROOT / ".env.example").read_text(encoding="utf-8")
        assert f"INVORA_TRON_TEST_TOKEN_CONTRACT={NILE_USDT}" in text

    def test_guide_matches_documentation(self) -> None:
        text = (ROOT / "docs" / "NILE_TOKEN_GUIDE.md").read_text(encoding="utf-8")
        assert NILE_USDT in text

    def test_testnet_doc_matches_documentation(self) -> None:
        text = (ROOT / "docs" / "TESTNET.md").read_text(encoding="utf-8")
        assert NILE_USDT in text

    def test_decimals_documented_as_six(self) -> None:
        """Шесть знаков — как у настоящего USDT: иначе репетиция врёт."""
        text = (ROOT / ".env.example").read_text(encoding="utf-8")
        assert "INVORA_TRON_TEST_TOKEN_DECIMALS=6" in text

    def test_mainnet_contract_is_different(self) -> None:
        """Тестовый токен не должен совпасть с боевым контрактом."""
        assert NILE_USDT != TRON_USDT.contract


@pytest.fixture
def use_settings(monkeypatch):
    """Подменить настройки, которые читает реестр активов."""

    def _apply(**overrides) -> Settings:
        base = {"secret_key": VALID_SECRET}
        base.update(overrides)
        settings = Settings(**base)
        monkeypatch.setattr("invora.core.config.get_settings", lambda: settings)
        return settings

    return _apply


class TestMainnet:
    def test_returns_canonical_usdt(self, use_settings) -> None:
        use_settings(tron_network="mainnet")
        assert get_asset("tron", "USDT") is TRON_USDT

    def test_test_token_is_ignored(self, use_settings) -> None:
        """Опечатка в сети не должна подменить боевой контракт."""
        use_settings(tron_network="mainnet", tron_test_token_contract=NILE_TOKEN)
        assert get_asset("tron", "USDT") is TRON_USDT
        assert tron_test_asset() is None

    def test_verified_asset_still_verified(self, use_settings) -> None:
        use_settings(tron_network="mainnet")
        assert is_verified(TRON_USDT) is True


class TestTestnetWithToken:
    def test_override_is_returned(self, use_settings) -> None:
        use_settings(
            tron_network="nile",
            tron_test_token_contract=NILE_TOKEN,
            tron_test_token_decimals=6,
        )
        asset = get_asset("tron", "USDT")
        assert asset.contract == NILE_TOKEN
        assert asset.decimals == 6
        assert asset.network == "tron"

    def test_override_counts_as_verified(self, use_settings) -> None:
        """Контракт задал владелец сервиса, а не мерчант."""
        use_settings(tron_network="nile", tron_test_token_contract=NILE_TOKEN)
        assert is_verified(get_asset("tron", "USDT")) is True

    def test_custom_decimals_are_respected(self, use_settings) -> None:
        use_settings(
            tron_network="nile",
            tron_test_token_contract=NILE_TOKEN,
            tron_test_token_decimals=18,
        )
        assert get_asset("tron", "USDT").decimals == 18

    def test_assets_for_network_returns_override(self, use_settings) -> None:
        use_settings(tron_network="nile", tron_test_token_contract=NILE_TOKEN)
        assets = assets_for_network("tron")
        assert len(assets) == 1
        assert assets[0].contract == NILE_TOKEN

    def test_other_networks_unaffected(self, use_settings) -> None:
        use_settings(tron_network="nile", tron_test_token_contract=NILE_TOKEN)
        bsc = assets_for_network("bsc")
        assert bsc and all(asset.network == "bsc" for asset in bsc)


class TestTestnetWithoutToken:
    def test_get_asset_fails_loudly(self, use_settings) -> None:
        """Тихий откат к mainnet-контракту означал бы инвойсы без платежей."""
        use_settings(tron_network="nile", tron_test_token_contract="")
        with pytest.raises(UnknownAsset, match="TEST_TOKEN_CONTRACT"):
            get_asset("tron", "USDT")

    def test_message_points_to_documentation(self, use_settings) -> None:
        use_settings(tron_network="nile", tron_test_token_contract="")
        with pytest.raises(UnknownAsset, match="docs/TESTNET.md"):
            get_asset("tron", "USDT")

    def test_no_assets_available_for_network(self, use_settings) -> None:
        use_settings(tron_network="nile", tron_test_token_contract="")
        assert assets_for_network("tron") == []

    def test_whitespace_contract_is_treated_as_missing(self, use_settings) -> None:
        use_settings(tron_network="nile", tron_test_token_contract="   ")
        assert tron_test_asset() is None
        with pytest.raises(UnknownAsset):
            get_asset("tron", "USDT")

    def test_other_assets_still_work(self, use_settings) -> None:
        use_settings(tron_network="nile", tron_test_token_contract="")
        assert get_asset("bsc", "USDT").network == "bsc"
