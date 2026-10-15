"""Воркер-конфирмер: подтверждения, перевод в `paid` и откат по реоргу.

Две обязанности, и вторая важнее первой.

Подтверждения: перевод получает статус `confirmed`, когда набрано
`confirmations_required` блоков. Только после этого инвойс становится `paid`
и мерчанту уходит `payment.confirmed`.

Реорг: если хеш блока на уже подтверждённой высоте изменился, значит
содержимое цепи переписали. Такой перевод обязан откатиться, а мерчант —
получить `payment.reverted`: он мог уже выдать товар.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm import selectinload

from invora.chains.base import BlockReader, ChainError
from invora.db.models import (
    Invoice,
    Merchant,
    Transaction,
    TransactionStatus,
    Wallet,
)
from invora.services.billing import grant_paid_topups
from invora.services.matching import promote_confirmed, revert_transaction
from invora.services.webhooks import notify_payment_confirmed, notify_payment_reverted

logger = logging.getLogger(__name__)


@dataclass
class ConfirmResult:
    latest_block: int = 0
    transactions_advanced: int = 0
    transactions_confirmed: int = 0
    invoices_paid: int = 0
    transactions_reorged: int = 0
    notifications_queued: int = 0
    hashes_checked: int = 0
    #: Сколько пакетов начислено по оплаченным счетам на пополнение.
    packages_granted: int = 0


class Confirmer:
    def __init__(
        self,
        *,
        session_factory: async_sessionmaker[AsyncSession],
        client: BlockReader,
        network: str | None = None,
        reorg_window: int = 20,
    ) -> None:
        self._session_factory = session_factory
        self._client = client
        self._network = network or getattr(client, "network", "tron")
        self._reorg_window = reorg_window

    async def _address_for(self, session: AsyncSession, invoice: Invoice) -> str | None:
        return await session.scalar(
            select(Wallet.address).where(Wallet.id == invoice.wallet_id)
        )

    async def _advance_confirmations(
        self, session: AsyncSession, latest: int, result: ConfirmResult
    ) -> None:
        statement = (
            select(Transaction)
            .where(
                Transaction.network == self._network,
                Transaction.status.in_(
                    (TransactionStatus.DETECTED, TransactionStatus.CONFIRMING)
                ),
                Transaction.reorged_at.is_(None),
            )
            .options(selectinload(Transaction.invoice))
        )
        for tx in (await session.execute(statement)).scalars().all():
            invoice = tx.invoice
            if invoice is None:
                continue
            confirmations = max(0, latest - tx.block_number + 1)
            if confirmations == tx.confirmations:
                continue
            tx.confirmations = confirmations
            result.transactions_advanced += 1

            if confirmations < invoice.confirmations_required:
                tx.status = TransactionStatus.CONFIRMING
                continue

            tx.status = TransactionStatus.CONFIRMED
            result.transactions_confirmed += 1
            if not await promote_confirmed(
                session, invoice=invoice, confirmations=confirmations
            ):
                continue

            result.invoices_paid += 1
            merchant = await session.get(Merchant, invoice.merchant_id)
            address = await self._address_for(session, invoice)
            if merchant is None or address is None:
                continue
            if await notify_payment_confirmed(
                session,
                merchant=merchant,
                invoice=invoice,
                address=address,
                tx_hash=tx.tx_hash,
                confirmations=confirmations,
            ):
                result.notifications_queued += 1

    async def _detect_reorgs(self, session: AsyncSession, result: ConfirmResult) -> None:
        """Проверить, что подтверждённые переводы всё ещё лежат в тех же блоках.

        Проверяются только высоты, где есть подтверждённые переводы: опрашивать
        весь диапазон было бы на порядок дороже и бессмысленно.
        """
        statement = (
            select(Transaction.block_number, Transaction.block_hash)
            .where(
                Transaction.network == self._network,
                Transaction.status == TransactionStatus.CONFIRMED,
                Transaction.reorged_at.is_(None),
                Transaction.block_hash.is_not(None),
            )
            .distinct()
            .order_by(Transaction.block_number.desc())
            .limit(self._reorg_window)
        )
        heights = (await session.execute(statement)).all()

        for block_number, stored_hash in heights:
            try:
                current_hash = await self._client.block_hash(block_number)
            except ChainError as exc:
                logger.warning("хеш блока %s не получен: %s", block_number, exc)
                continue
            result.hashes_checked += 1
            if current_hash is None or current_hash == stored_hash:
                continue

            logger.error(
                "реорг на высоте %s: хеш был %s, стал %s",
                block_number,
                stored_hash,
                current_hash,
            )
            affected = (
                (
                    await session.execute(
                        select(Transaction)
                        .where(
                            Transaction.network == self._network,
                            Transaction.block_number == block_number,
                            Transaction.reorged_at.is_(None),
                        )
                        .options(selectinload(Transaction.invoice))
                    )
                )
                .scalars()
                .all()
            )
            for tx in affected:
                invoice = await revert_transaction(
                    session,
                    tx,
                    reason=f"хеш блока {block_number} изменился",
                )
                result.transactions_reorged += 1
                if invoice is None:
                    continue
                merchant = await session.get(Merchant, invoice.merchant_id)
                address = await self._address_for(session, invoice)
                if merchant is None or address is None:
                    continue
                if await notify_payment_reverted(
                    session,
                    merchant=merchant,
                    invoice=invoice,
                    address=address,
                    tx_hash=tx.tx_hash,
                    reason=f"реорг на высоте {block_number}",
                ):
                    result.notifications_queued += 1
                # И владельцу сервиса. Откат блока — самое дорогое событие
                # из тихих: мерчант уже мог выдать товар по прошлому
                # уведомлению, и теперь товар выдан, а денег нет. Продавец
                # узнает об этом из своего уведомления, но решение — отзывать
                # товар или нет — часто требует разговора с ним, и начинать
                # его лучше не с его письма. Ключ описывает конкретную
                # высоту: повторные проходы тревогу не повторяют.
                from invora.services.alerts import alert_owners_from_env

                await alert_owners_from_env(
                    session,
                    text=(
                        f"{self._network}: откат блока на высоте {block_number}. "
                        f"Инвойс #{invoice.id} («{merchant.title}») откатан, "
                        "мерчанту отправлено событие payment.reverted. Товар "
                        "мог быть уже выдан — стоит связаться с мерчантом"
                    ),
                    dedup_key=f"reorg:{self._network}:{block_number}",
                )

    async def run_once(self) -> ConfirmResult:
        async with self._session_factory() as session:
            result = ConfirmResult()
            result.latest_block = await self._client.latest_block()
            await self._advance_confirmations(session, result.latest_block, result)
            await self._detect_reorgs(session, result)
            # Начисление пакетов по оплаченным счетам на пополнение. Делается
            # здесь, а не по кнопке в боте: мерчант может перевести деньги
            # и закрыть бота, и тогда его платёж остался бы на нашем кошельке
            # без пакета — а узнать об этом было бы неоткуда.
            result.packages_granted = len(await grant_paid_topups(session))
            await session.commit()
            return result
