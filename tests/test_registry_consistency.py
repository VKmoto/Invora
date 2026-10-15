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
from invora.core.assets import (
    NATIVE_DECIMALS,
    NATIVE_SYMBOLS,
    VERIFIED_ASSETS,
    assets_for_network,
)
from invora.db.models import Plan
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

    def test_every_verified_network_has_a_normalizer(self) -> None:
        """У каждого проверенного актива есть способ привести адрес к канону.

        Без нормализатора кошелёк не добавить: тот же адрес в другой форме
        записи не совпадёт сам с собой, и платёж на него не найдётся.
        """
        missing = sorted(verified_networks() - set(supported_networks()))
        assert missing == [], f"сети без нормализатора адресов: {missing}"

    def test_all_verified_networks_are_open_to_merchants(self) -> None:
        """Продавцу предлагаются все сети, активы которых проверены.

        На этапе функционального тестирования нужны настоящие переводы
        в каждой сети. Если сеть появится в реестре, но не в этом списке,
        проверить её будет некому — и наоборот, «открытая» сеть без актива
        привела бы к пустому шагу выбора монеты.
        """
        from invora.bot.keyboards import MERCHANT_NETWORKS

        assert set(MERCHANT_NETWORKS) == verified_networks()

    def test_merchant_networks_have_a_normalizer(self) -> None:
        """Нельзя предложить сеть, адрес которой мы не умеем привести к канону."""
        from invora.bot.keyboards import MERCHANT_NETWORKS

        unknown = sorted(set(MERCHANT_NETWORKS) - set(supported_networks()))
        assert unknown == [], f"сети без нормализатора адресов: {unknown}"

    def test_merchant_networks_have_verified_assets(self) -> None:
        from invora.bot.keyboards import MERCHANT_NETWORKS

        missing = sorted(set(MERCHANT_NETWORKS) - verified_networks())
        assert missing == [], f"сети без проверенного актива: {missing}"

    def test_every_network_offers_at_least_one_asset(self) -> None:
        """Шаг выбора монеты не должен оказаться пустым."""
        from invora.bot.keyboards import MERCHANT_NETWORKS

        for network in MERCHANT_NETWORKS:
            assert assets_for_network(network), f"в сети {network} нет активов"

    def test_native_coins_are_known_for_every_network(self) -> None:
        """Без имени монеты сети плательщику не объяснить, что он прислал.

        Проверено на живом платеже: человек отправил TRX, и без этой записи
        в очереди ручной привязки он увидел бы «USDT» — то есть решил бы,
        что платёж дошёл.
        """
        for network in verified_networks():
            assert network in NATIVE_SYMBOLS, f"нет имени монеты сети для {network}"
            assert network in NATIVE_DECIMALS, f"нет знаков монеты сети для {network}"


class TestAddressFormats:
    """Каждая сеть принимает свой формат адреса и отвергает чужой."""

    #: Настоящие адреса: по одному на сеть, в том виде, в каком их присылают.
    ADDRESSES = {
        "tron": "TR7NHqjeKQxGTCi8q8ZY4pL8otSzgjLj6t",
        "bsc": "0x55d398326f99059fF775485246999027B3197955",
        "ton": "0:b113a994b5024a16719f69139328eb759596c38a25f59028b146fecdc3621dfe",
        "solana": "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v",
    }

    def test_own_address_is_accepted(self) -> None:
        from invora.chains import normalize_address

        for network, address in self.ADDRESSES.items():
            normalized = normalize_address(network, address)
            assert normalized, network
            # Каноническая форма устойчива: повторная нормализация не меняет
            # результат. Иначе адрес кошелька и адрес из перевода разошлись бы.
            assert normalize_address(network, normalized) == normalized, network

    def test_address_of_another_network_is_refused(self) -> None:
        """Адрес из чужой сети обязан быть отвергнут, а не принят молча.

        Самая вероятная ошибка при ручном копировании: человек выбрал TON,
        а вставил адрес Solana. Кошелёк, который никто не прочитает, — это
        платежи в никуда, поэтому отказ обязан быть громким.

        Исключение одно и оно настоящее: Tron и EVM-сети делят одно
        пространство адресов (20 байт), поэтому адрес BSC в форме `0x…`
        ЯВЛЯЕТСЯ корректным адресом Tron — это тот же счёт. Такую пару
        проверка пропускает сознательно.
        """
        from invora.chains import normalize_address
        from invora.chains.base import UnsupportedAddress

        allowed = {("tron", "bsc")}
        for network, address in self.ADDRESSES.items():
            for other, foreign in self.ADDRESSES.items():
                if other == network or (network, other) in allowed:
                    continue
                with pytest.raises(UnsupportedAddress):
                    normalize_address(network, foreign)

    def test_tron_and_evm_share_the_address_space(self) -> None:
        """Обратная сторона: адрес BSC для Tron — законный, а не ошибка.

        У Tron каноническая форма — байт `41` плюс те же 20 байт, что и в EVM.
        Поэтому проверка выше эту пару пропускает, и это записано проверкой,
        а не забыто.
        """
        from invora.chains import normalize_address

        evm = self.ADDRESSES["bsc"]
        assert normalize_address("tron", evm)
        # Но канонические формы разные: Tron приводит к base58 с префиксом T.
        assert normalize_address("tron", evm).startswith("T")

    def test_bsc_address_is_case_insensitive(self) -> None:
        """EIP-55 адрес приходит в разном регистре — канон один.

        Перевод из цепи приходит в нижнем регистре, а человек копирует адрес
        в смешанном. Если не привести оба к одной форме, платёж не найдётся.
        """
        from invora.chains import normalize_address

        mixed = self.ADDRESSES["bsc"]
        assert normalize_address("bsc", mixed) == normalize_address("bsc", mixed.lower())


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


def test_unknown_network_refuses_politely() -> None:
    """Сеть, которой у нас нет, отказывает с объяснением, а не молча.

    Отказ должен называть доступные сети: иначе человек не поймёт, дело
    в его адресе или в том, что сеть не поддерживается.
    """
    from invora.chains import normalize_address
    from invora.chains.base import UnsupportedAddress

    with pytest.raises(UnsupportedAddress) as exc:
        normalize_address("doge", "любой-адрес")

    assert "не поддерживается" in str(exc.value)
    assert "доступные" in str(exc.value).lower()


class TestUnreadNetworksAreLoud:
    """Кошелёк в сети без читателя — это молчание, и о нём сообщают.

    Самый неприятный отказ в приёме платежей: продавец добавил кошелёк,
    счета выставляются, клиент заплатил — а сервис ничего не заметил,
    потому что сеть не читается. Ошибки нет ни одной, есть тишина.
    """

    async def test_wallet_in_unread_network_is_found(self, session_factory) -> None:
        from invora.db.models import Merchant, Wallet, WalletMode
        from invora.workers.main import warn_about_unread_networks

        async with session_factory() as session:
            merchant = Merchant(telegram_id=555_001, title="Тест", plan=Plan.FREE)
            session.add(merchant)
            await session.flush()
            session.add(
                Wallet(
                    merchant_id=merchant.id,
                    network="solana",
                    asset="USDC",
                    address="EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v",
                    address_norm="EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v",
                    mode=WalletMode.AMOUNT,
                )
            )
            await session.commit()

        unread = await warn_about_unread_networks(session_factory, {"tron"})
        assert unread == ["solana"]

    async def test_read_network_is_not_reported(self, session_factory) -> None:
        """Обратная сторона: читаемую сеть в предупреждение не тащим.

        Предупреждение, которое срабатывает всегда, перестают читать.
        """
        from invora.db.models import Merchant, Wallet, WalletMode
        from invora.workers.main import warn_about_unread_networks

        async with session_factory() as session:
            merchant = Merchant(telegram_id=555_002, title="Тест", plan=Plan.FREE)
            session.add(merchant)
            await session.flush()
            session.add(
                Wallet(
                    merchant_id=merchant.id,
                    network="tron",
                    asset="USDT",
                    address="TR7NHqjeKQxGTCi8q8ZY4pL8otSzgjLj6t",
                    address_norm="TR7NHqjeKQxGTCi8q8ZY4pL8otSzgjLj6t",
                    mode=WalletMode.AMOUNT,
                )
            )
            await session.commit()

        assert await warn_about_unread_networks(session_factory, {"tron"}) == []

    async def test_disabled_wallet_is_not_reported(self, session_factory) -> None:
        """Отключённый кошелёк не читается намеренно — это не расхождение."""
        from invora.db.models import Merchant, Wallet, WalletMode
        from invora.workers.main import warn_about_unread_networks

        async with session_factory() as session:
            merchant = Merchant(telegram_id=555_003, title="Тест", plan=Plan.FREE)
            session.add(merchant)
            await session.flush()
            session.add(
                Wallet(
                    merchant_id=merchant.id,
                    network="solana",
                    asset="USDC",
                    address="EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v",
                    address_norm="EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v",
                    mode=WalletMode.AMOUNT,
                    is_active=False,
                )
            )
            await session.commit()

        assert await warn_about_unread_networks(session_factory, {"tron"}) == []
