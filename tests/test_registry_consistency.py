"""Согласованность реестра активов, адаптеров и интерфейса.

ЗАЧЕМ ЭТОТ НАБОР. Три списка в проекте описывают одно и то же с разных
сторон, и разойтись они могут молча:

  * `core/assets.py` — какие монеты считаются настоящими;
  * `chains/` — какие сети мы умеем читать и чьи адреса умеем приводить
    к канонической форме;
  * бот — какие сети предлагаются продавцу.

Расхождение между первым и вторым уже случалось: актив числился проверенным,
а воркеры эту сеть не читали вовсе. Снаружи это выглядело бы так: кошелёк
добавлен, счета выставляются, платежи приходят — и сервис молчит. Худший
из возможных отказов, потому что незаметный.

Здесь проверяются сами правила соответствия, а не конкретные списки: добавит
кто-то сеть в реестр, не подключив адаптер, — упадёт проверка, а не продажа.
"""

from __future__ import annotations

import pytest

from invora.chains import supported_networks
from invora.core.assets import NATIVE_DECIMALS, NATIVE_SYMBOLS, VERIFIED_ASSETS
from invora.core.config import Settings
from invora.core.security import SecretBox
from invora.workers.main import build_adapters

#: Настройки, включающие все четыре сети: так проверка не зависит от того,
#: что задано в окружении машины, где её запустили.
ALL_NETWORKS = Settings(
    secret_key=SecretBox.generate_key(),
    tron_rpc_urls="https://api.trongrid.io",
    bsc_rpc_urls="https://bsc.publicnode.com",
    ton_api_url="https://toncenter.com/api/v3",
    solana_rpc_urls="https://api.mainnet-beta.solana.com",
)


def verified_networks() -> set[str]:
    return {asset.network for asset in VERIFIED_ASSETS}


class TestVerifiedAssetsAreReadable:
    """Проверенный актив обязан кем-то читаться."""

    def test_every_verified_network_has_an_adapter(self) -> None:
        """Иначе кошелёк разрешён, а платежи в нём никто не ищет.

        Именно это и было с TON: актив числился проверенным, а сеть
        в план воркеров не попадала. Молчание сервиса на входящий платёж —
        самый неприятный отказ из возможных.
        """
        adapters = {adapter.network for adapter in build_adapters(ALL_NETWORKS)}
        missing = sorted(verified_networks() - adapters)
        assert missing == [], (
            f"активы объявлены проверенными, но сети не читаются: {missing}"
        )

    def test_only_tron_is_on_by_default(self) -> None:
        """Tron работает сразу, остальные сети включаются явно.

        У Tron адрес узла задан по умолчанию — это основная сеть проекта.
        У остальных по умолчанию пусто, и адаптер не создаётся: читать
        сеть без адреса узла нечем. Поэтому «включена» для них означает
        «кто-то осознанно задал настройку», а не «появилась сама».
        """
        empty = Settings(secret_key=SecretBox.generate_key())
        assert {adapter.network for adapter in build_adapters(empty)} == {"tron"}


class TestMerchantFacingNetworks:
    """Что предлагается продавцу, должно быть технически возможно."""

    def test_merchant_networks_have_a_normalizer(self) -> None:
        """Нельзя предложить сеть, адрес которой мы не умеем привести к канону.

        Ненормализованный адрес — это платёж, который не найдётся: тот же
        кошелёк в другой форме записи не совпадёт сам с собой.
        """
        from invora.bot.keyboards import MERCHANT_NETWORKS

        unknown = sorted(set(MERCHANT_NETWORKS) - set(supported_networks()))
        assert unknown == [], f"сети без нормализатора адресов: {unknown}"

    def test_merchant_networks_have_verified_assets(self) -> None:
        from invora.bot.keyboards import MERCHANT_NETWORKS

        missing = sorted(set(MERCHANT_NETWORKS) - verified_networks())
        assert missing == [], f"сети без проверенного актива: {missing}"

    def test_native_coins_are_known_for_every_network(self) -> None:
        """Без имени монеты сети плательщику не объяснить, что он прислал.

        Проверено на живом платеже: человек отправил TRX, и без этой записи
        в очереди ручной привязки он увидел бы «USDT» — то есть решил бы,
        что платёж дошёл.
        """
        for network in verified_networks():
            assert network in NATIVE_SYMBOLS, f"нет имени монеты сети для {network}"
            assert network in NATIVE_DECIMALS, f"нет знаков монеты сети для {network}"


class TestConfirmationsPerNetwork:
    """Число подтверждений берётся из настроек своей сети."""

    def test_each_network_has_its_own_value(self) -> None:
        """Единицы у сетей разные: 19 блоков, 20 секунд и 32 слота — не одно и то же."""
        from invora.api.routes.invoices import confirmations_for
        from invora.core.assets import get_asset

        settings = Settings(
            secret_key=SecretBox.generate_key(),
            tron_confirmations=19,
            bsc_confirmations=15,
            ton_confirmations_seconds=20,
            solana_confirmations=32,
        )

        assert confirmations_for(settings, get_asset("tron", "USDT")) == 19
        assert confirmations_for(settings, get_asset("bsc", "USDT")) == 15
        assert confirmations_for(settings, get_asset("ton", "USDT")) == 20
        assert confirmations_for(settings, get_asset("solana", "USDC")) == 32

    def test_bsc_does_not_borrow_the_tron_value(self) -> None:
        """Раньше настройка BSC не читалась, и подставлялось значение Tron.

        Проверка держит именно этот случай: значения специально разные,
        поэтому подмена видна сразу.
        """
        from invora.api.routes.invoices import confirmations_for
        from invora.core.assets import get_asset

        settings = Settings(
            secret_key=SecretBox.generate_key(),
            tron_confirmations=7,
            bsc_confirmations=99,
        )
        assert confirmations_for(settings, get_asset("bsc", "USDT")) == 99
        assert confirmations_for(settings, get_asset("tron", "USDT")) == 7


class TestNoStaleWarnings:
    """Устаревшие предупреждения в реестре не должны оставаться."""

    def test_registry_has_no_do_not_use_heading(self) -> None:
        """Заголовок «требует доработки» над проверенным активом устарел.

        Он уже один раз ввёл в заблуждение: TON стоял под ним, хотя адаптер
        к тому времени читал сеть. Читатель верит заголовку, а не коду.
        """
        from pathlib import Path

        source = (
            Path(__file__).resolve().parents[1] / "src" / "invora" / "core" / "assets.py"
        ).read_text(encoding="utf-8")
        assert "Требует доработки" not in source

    def test_unverified_list_is_empty_or_explained(self) -> None:
        """Непроверенных активов нет — значит и включать нечего."""
        from invora.core.assets import UNVERIFIED_ASSETS

        assert UNVERIFIED_ASSETS == ()


@pytest.mark.parametrize("network", ["ton", "solana"])
def test_networks_without_normalizer_refuse_politely(network: str) -> None:
    """Сеть без нормализатора отказывает с объяснением, а не молча.

    Это и есть то, что осталось «доработать» для TON: кошелёк добавить
    нельзя, но отказ понятный — человеку видно, что дело в поддержке сети,
    а не в его адресе.
    """
    from invora.chains import normalize_address
    from invora.chains.base import UnsupportedAddress

    with pytest.raises(UnsupportedAddress) as exc:
        normalize_address(network, "любой-адрес")

    assert "не поддерживается" in str(exc.value)
    assert "доступные" in str(exc.value).lower()
