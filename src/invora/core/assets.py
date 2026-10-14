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

# --- Требует доработки перед включением в прод ---
# Контракт USDT jetton в TON **проверен**: параметры запрошены у цепи
# (name = "Tether USD", symbol = "USD₮", decimals = 6), адрес сверен в обеих
# формах, а адаптер разобрал настоящие переводы на живой сети
# (`scripts/verify_ton.py`). Актив остаётся непроверенным по другой причине:
# воркеры ещё не читают TON — `build_adapters` его не создаёт. Включить его
# сейчас значило бы разрешить кошелёк TON в интерфейсе, который никто
# не сканирует: платежи приходили бы, а сервис молчал. Это тот самый отказ,
# от которого мы защищаемся везде остальном.
TON_USDT = Asset(
    network="ton",
    symbol="USDT",
    contract="0:b113a994b5024a16719f69139328eb759596c38a25f59028b146fecdc3621dfe",
    decimals=6,
)

#: Активы, разрешённые к использованию в проде.
#:
#: TON попал сюда не по расписанию, а после проверок: параметры контракта
#: запрошены у сети (name, symbol, decimals), разбор переводов jetton проверен
#: на настоящих записях, адаптер подключён к воркерам и проверен сквозным
#: прогоном на живом переводе главной сети (scripts/rehearse_ton_payment.py).
VERIFIED_ASSETS: tuple[Asset, ...] = (
    TRON_USDT,
    BSC_USDT,
    SOLANA_USDC,
    SOLANA_USDT,
    TON_USDT,
)

#: Активы, которые ещё нельзя включать в проде.
UNVERIFIED_ASSETS: tuple[Asset, ...] = ()

#: Монеты сетей: как они называются в кошельке и сколько у них знаков после
#: запятой. Нужны не для приёма платежей — принимать монеты сети мы не умеем, —
#: а чтобы СКАЗАТЬ плательщику, что он отправил не то.
#:
#: Без этого несопоставленный перевод TRX показался бы мерчанту как «USDT»:
#: в очереди ручной привязки сумма выводится вместе с активом кошелька, а
#: кошелёк у нас токен-ный. Мерчант прочитал бы «1.006897 USDT» там, где
#: пришло 1.006897 TRX, и решил бы, что платёж дошёл. Проверено на живом
#: платеже: именно так и отправили.
NATIVE_SYMBOLS: dict[str, str] = {
    "tron": "TRX",
    "bsc": "BNB",
    "ton": "TON",
    "solana": "SOL",
}

#: Знаков после запятой у монеты сети: TRX считается в sun (6), BNB в wei (18),
#: TON и SOL в нано (9).
NATIVE_DECIMALS: dict[str, int] = {"tron": 6, "bsc": 18, "ton": 9, "solana": 9}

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
