"""Реестр активов: канонические контракты и десятичные.

Единственное место, где записаны адреса контрактов и decimals. Разбросанные
по коду значения `decimals` — самая частая причина неверных сумм: у USDT в
Tron 6 знаков, а у BSC-USD — 18, и перепутать их означает ошибиться в 10^12 раз.

⚠️ Контракты помечены `verified`. Непроверенные нельзя включать в проде:
подмена адреса контракта означает приём фейкового токена за настоящий.
"""

from __future__ import annotations

from invora.core.money import Asset

# --- Проверенные ---

TRON_USDT = Asset(
    network="tron",
    symbol="USDT",
    contract="TR7NHqjeKQxGTCi8q8ZY4pL8otSzgjLj6t",
    decimals=6,
)

BSC_USDT = Asset(
    network="bsc",
    symbol="USDT",
    contract="0x55d398326f99059ff775485246999027b3197955",
    decimals=18,  # Binance-Peg BSC-USD, а не 6 — см. docstring модуля
)

SOLANA_USDC = Asset(
    network="solana",
    symbol="USDC",
    contract="EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v",
    decimals=6,
)

SOLANA_USDT = Asset(
    network="solana",
    symbol="USDT",
    contract="Es9vMFrzaCERmJfrF4H2FYD4KCoNkY11McCe8BenwNYB",
    decimals=6,
)

# --- Требует проверки перед включением в прод ---
# USDT jetton в TON и адрес стейкинга/мастер-контракта нужно подтвердить
# по официальному источнику: docs/ARCHITECTURE.md §12, пункт 6.
TON_USDT = Asset(
    network="ton",
    symbol="USDT",
    contract="",  # ЗАПОЛНИТЬ после проверки
    decimals=6,
)

#: Активы, разрешённые к использованию в проде.
VERIFIED_ASSETS: tuple[Asset, ...] = (TRON_USDT, BSC_USDT, SOLANA_USDC, SOLANA_USDT)

#: Активы, которые ещё нельзя включать в проде.
UNVERIFIED_ASSETS: tuple[Asset, ...] = (TON_USDT,)

REGISTRY: dict[tuple[str, str], Asset] = {
    (asset.network, asset.symbol.upper()): asset
    for asset in (*VERIFIED_ASSETS, *UNVERIFIED_ASSETS)
}


class UnknownAsset(LookupError):
    """Актив не зарегистрирован в реестре."""


def tron_test_asset() -> Asset | None:
    """Тестовый TRC20-токен для сети Nile, если он задан оператором.

    В тестнете Tron настоящего USDT нет — его там физически не существует.
    Поэтому контракт задаёт владелец сервиса явно, и только он: мерчант
    не может подсунуть свой контракт. Актив считается доверенным, потому что
    значение пришло из конфигурации, а не из пользовательского ввода.

    Возвращает None на mainnet: там источник правды — `VERIFIED_ASSETS`.
    """
    from invora.core.config import get_settings

    settings = get_settings()
    if settings.tron_network == "mainnet":
        return None
    contract = settings.tron_test_token_contract.strip()
    if not contract:
        return None
    return Asset(
        network="tron",
        symbol="USDT",
        contract=contract,
        decimals=settings.tron_test_token_decimals,
    )


def _testnet_token_missing() -> bool:
    """Тестовая сеть, но тестовый токен не задан."""
    from invora.core.config import get_settings

    settings = get_settings()
    return (
        settings.tron_network != "mainnet"
        and not settings.tron_test_token_contract.strip()
    )


def get_asset(network: str, symbol: str) -> Asset:
    key = (network.strip().lower(), symbol.strip().upper())

    if key == ("tron", "USDT"):
        override = tron_test_asset()
        if override is not None:
            return override
        if _testnet_token_missing():
            # Молчаливый откат к mainnet-контракту означал бы поиск токена,
            # которого в этой сети нет: инвойсы создавались бы, а платежи
            # не находились. Лучше отказать сразу и громко.
            raise UnknownAsset(
                "на тестовой сети Tron настоящего USDT нет: задайте "
                "INVORA_TRON_TEST_TOKEN_CONTRACT и INVORA_TRON_TEST_TOKEN_DECIMALS. "
                "См. docs/TESTNET.md"
            )

    try:
        return REGISTRY[key]
    except KeyError as exc:
        known = ", ".join(f"{net}:{sym}" for net, sym in sorted(REGISTRY))
        raise UnknownAsset(
            f"актив {network}:{symbol} не зарегистрирован. Известные: {known}"
        ) from exc


def is_verified(asset: Asset) -> bool:
    override = tron_test_asset()
    if override is not None and asset == override:
        # Доверенный по конфигурации: значение задал владелец сервиса.
        return True
    return asset in VERIFIED_ASSETS


def assets_for_network(network: str) -> list[Asset]:
    if network.lower() == "tron":
        override = tron_test_asset()
        if override is not None:
            return [override]
        if _testnet_token_missing():
            # На этой сети нечего принимать — и интерфейс не должен это скрывать.
            return []
    return [asset for asset in VERIFIED_ASSETS if asset.network == network.lower()]
