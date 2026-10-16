"""Работа с адресами разных сетей.

Нормализация адреса — не косметика: TRC20-платёж, найденный по адресу
в формате `41...`, не совпадёт с тем же адресом в base58, и платёж будет
потерян. Поэтому у каждой сети есть ровно одна каноническая форма, и
приведение к ней обязательно и при добавлении кошелька, и при матчинге.
"""

from __future__ import annotations

from invora.i18n import t
from invora.chains.base import ChainError, TransferEvent, UnsupportedAddress
from invora.chains.evm import normalize_address as normalize_evm_address
from invora.chains.solana import normalize_address as normalize_solana_address
from invora.chains.ton import normalize_address as normalize_ton_address
from invora.chains.tron import normalize_address as normalize_tron_address

#: Реестр нормализаторов. Сеть без нормализатора не может быть подключена —
#: молча принимать адрес в неизвестном формате опаснее, чем отказать.
#: Добавление сети требует и записи здесь, и верифицированного актива
#: в `core.assets`, иначе кошелёк не пройдёт проверку при добавлении.
#:
#: Здесь все четыре сети, которые есть в реестре активов. Согласованность
#: проверяется: у каждого проверенного актива обязан быть нормализатор
#: (см. `tests/test_registry_consistency.py`).
_NORMALIZERS = {
    "tron": normalize_tron_address,
    "bsc": normalize_evm_address,
    "ton": normalize_ton_address,
    "solana": normalize_solana_address,
}


def supported_networks() -> tuple[str, ...]:
    return tuple(sorted(_NORMALIZERS))


def normalize_address(network: str, address: str) -> str:
    """Привести адрес к канонической форме для указанной сети."""
    normalizer = _NORMALIZERS.get(network.strip().lower())
    if normalizer is None:
        raise UnsupportedAddress(
                    t(
                        "err.network.unsupported",
                        network=repr(network),
                        known=", ".join(supported_networks()),
                    )
                )
    return normalizer(address)


__all__ = [
    "ChainError",
    "TransferEvent",
    "UnsupportedAddress",
    "normalize_address",
    "supported_networks",
]
