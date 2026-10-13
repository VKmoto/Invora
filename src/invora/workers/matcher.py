"""Воркер-матчер Tron: сканирует блоки и сопоставляет переводы с инвойсами.

Сканируются блоки, а не адреса: `gettransactioninfobyblocknum` отдаёт все
логи блока одним запросом, тогда как опрос «по адресу» требует запроса на
каждый адрес и упирается в лимиты бесплатных тарифов (см. §8 архитектуры).

Курсор двигается только после успешно прочитанного блока. Если провайдер
ответил ошибкой, проход останавливается: лучше задержаться, чем пропустить
блок с платежом.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from invora.chains.base import ChainError
from invora.chains.tron import TronClient
from invora.core.assets import UnknownAsset, get_asset, is_verified
from invora.db.models import Wallet
from invora.services.matching import MatchKind, record_transfer
from invora.workers.cursor import get_or_init_cursor, next_range

logger = logging.getLogger(__name__)

NETWORK_TRON = "tron"


@dataclass(frozen=True, slots=True)
class WalletBinding:
    """Кошелёк и контракт, который для него считается настоящим."""

    wallet: Wallet
    contract: str


@dataclass
class ScanResult:
    from_block: int | None = None
    to_block: int | None = None
    scanned_blocks: int = 0
    transfers_seen: int = 0
    matched: int = 0
    unmatched: int = 0
    duplicates: int = 0
    rejected: int = 0
    stopped_early: bool = False
    cursor: int = 0

    @property
    def did_work(self) -> bool:
        return self.scanned_blocks > 0


async def load_bindings(session: AsyncSession, network: str) -> dict[str, WalletBinding]:
    """Карта «нормализованный адрес → кошелёк и ожидаемый контракт».

    Кошельки с незарегистрированным или непроверенным активом пропускаются:
    принять фейковый токен за настоящий хуже, чем не принять ничего.
    """
    result = await session.execute(
        select(Wallet).where(Wallet.network == network, Wallet.is_active.is_(True))
    )
    bindings: dict[str, WalletBinding] = {}
    for wallet in result.scalars():
        try:
            asset = get_asset(wallet.network, wallet.asset)
        except UnknownAsset:
            logger.warning("кошелёк %s: актив %s не в реестре, пропущен", wallet.id, wallet.asset)
            continue
        if not is_verified(asset):
            logger.warning(
                "кошелёк %s: контракт актива %s не подтверждён, пропущен",
                wallet.id,
                asset.key,
            )
            continue
        bindings[wallet.address_norm] = WalletBinding(wallet=wallet, contract=asset.contract)
    return bindings


class TronMatcher:
    def __init__(
        self,
        *,
        session_factory: async_sessionmaker[AsyncSession],
        client: TronClient,
        network: str = NETWORK_TRON,
        safe_lag: int = 1,
        start_lag: int = 1,
        max_blocks_per_pass: int = 50,
    ) -> None:
        self._session_factory = session_factory
        self._client = client
        self._network = network
        self._safe_lag = safe_lag
        self._start_lag = start_lag
        self._max_blocks_per_pass = max_blocks_per_pass

    async def scan_once(self) -> ScanResult:
        async with self._session_factory() as session:
            bindings = await load_bindings(session, self._network)
            result = ScanResult()
            if not bindings:
                logger.info("нет активных кошельков для %s — сканировать нечего", self._network)
                return result

            latest = await self._client.latest_block()
            cursor = await get_or_init_cursor(
                session, self._network, latest, start_lag=self._start_lag
            )
            from_block, to_block = next_range(
                cursor.last_scanned_block,
                latest,
                safe_lag=self._safe_lag,
                max_blocks=self._max_blocks_per_pass,
            )
            result.from_block = from_block
            result.cursor = cursor.last_scanned_block

            if to_block < from_block:
                return result

            last_good = cursor.last_scanned_block
            for number in range(from_block, to_block + 1):
                try:
                    transfers = await self._client.transfers_in_block(number)
                except ChainError as exc:
                    # Курсор не двигаем: пропущенный блок = потерянный платёж.
                    logger.warning("блок %s не прочитан (%s), проход остановлен", number, exc)
                    result.stopped_early = True
                    break

                result.scanned_blocks += 1
                last_good = number
                for event in transfers:
                    result.transfers_seen += 1
                    binding = bindings.get(event.to_address)
                    if binding is None:
                        continue  # перевод не на наш адрес
                    outcome = await record_transfer(
                        session,
                        wallet=binding.wallet,
                        event=event,
                        expected_contract=binding.contract,
                    )
                    if outcome.kind is MatchKind.MATCHED:
                        result.matched += 1
                        logger.info(
                            "платёж найден: инвойс %s, %s raw, tx %s",
                            outcome.invoice_id,
                            event.amount_raw,
                            event.tx_hash,
                        )
                    elif outcome.kind is MatchKind.UNMATCHED:
                        result.unmatched += 1
                        logger.warning("несопоставленный перевод: %s", outcome.reason)
                    elif outcome.kind is MatchKind.DUPLICATE:
                        result.duplicates += 1
                    else:
                        result.rejected += 1

            cursor.last_scanned_block = last_good
            result.to_block = last_good
            result.cursor = last_good
            await session.commit()
            return result
