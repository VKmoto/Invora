"""MVP-стратегия: уникальная сумма на статичный адрес мерчанта.

Почему так, а не HD-деривация (см. docs/ARCHITECTURE.md §2):
  * мерчант вставляет обычный адрес — не нужен xpub и не нужно потом свипать;
  * средства приходят сразу в его основной кошелёк;
  * работает одинаково для любого токена и сети;
  * хвост суммы делает платёж различимым без поля memo, которого в TRC20 нет.

Плата за простоту: плательщик, округливший сумму, попадает в очередь
несопоставленных платежей. Поэтому в схеме есть `unmatched_transfers`.
"""

from __future__ import annotations

from invora.attribution.base import Allocation, AttributionError
from invora.core.money import MoneyError, allocate_unique_amount, tail_capacity
from invora.db.models import WalletMode


class AmountAttributionStrategy:
    """Уникальный хвост суммы. Хвост освобождается при закрытии инвойса."""

    mode = WalletMode.AMOUNT

    def allocate(
        self,
        *,
        wallet_address: str,
        base_raw: int,
        decimals: int,
        taken_raw: set[int] | frozenset[int],
        key: str,
    ) -> Allocation:
        if not wallet_address:
            raise AttributionError("у кошелька нет адреса")
        if tail_capacity(decimals) <= 0:
            raise AttributionError(
                f"актив с decimals={decimals} не поддерживает уникальные суммы: "
                "нужен кошелёк в режиме HD-деривации"
            )
        try:
            amount_raw, tail = allocate_unique_amount(base_raw, decimals, taken_raw, key)
        except MoneyError as exc:
            # Свободных хвостов нет — это не «ошибка ввода», а исчерпание ёмкости.
            # Наружу нужно отдать понятную причину, а не текст про хвосты.
            raise AttributionError(
                "свободные суммы на этом кошельке закончились: "
                "дождитесь истечения активных инвойсов или добавьте второй кошелёк"
            ) from exc
        return Allocation(
            address=wallet_address,
            amount_raw=amount_raw,
            amount_base_raw=base_raw,
            tail=tail,
            mode=self.mode,
        )

    def release(self, *, amount_raw: int, tail: int) -> None:
        """Освобождать нечего: источник истины — статус инвойса в БД.

        Частичный уникальный индекс `uq_invoice_active_amount` перестаёт
        учитывать строку, как только инвойс уходит из активных статусов.
        Метод оставлен, чтобы интерфейс не менялся при появлении HD-режима.
        """
        return None
