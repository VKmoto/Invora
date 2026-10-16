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

#: Сколько подтверждений ждать сверх порога, если хеш блока не читается.
#:
#: Хеш нужен, чтобы не подтвердить перевод из выброшенного блока. Но узел
#: может и не ответить (лимит, сетевой сбой), а ждать вечно нельзя: платежи
#: перестали бы подтверждаться вовсе — молча, и это хуже ошибки. Поэтому
#: после запаса перевод подтверждается, но с записью в журнал: «подтверждено
#: без проверки реорга». Десять блоков — это около тридцати секунд на Tron
#: и BSC, то есть запас, а не отсрочка.
UNVERIFIED_HASH_GRACE_BLOCKS = 10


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

            # СВЕРКА ХЕША ДО ПОДТВЕРЖДЕНИЯ. Подтверждения считаются
            # арифметикой по высоте, поэтому перевод из выброшенного блока
            # по высоте дойдёт до порога и был бы подтверждён — а мерчант
            # получил бы `payment.confirmed` по деньгам, которых в цепи уже
            # нет, и успел бы выдать товар (откат пришёл бы следующим
            # событием, секунды спустя). Дешевле не подтверждать вовсе:
            # сверка стоит одного запроса к узлу на подтверждение.
            state = await self._still_in_the_same_block(tx, result)
            if state is False:
                await self._revert(
                    session,
                    tx,
                    reason=f"блок {tx.block_number} заменён в цепи до подтверждения",
                    result=result,
                )
                continue
            if state is None and confirmations < (
                invoice.confirmations_required + UNVERIFIED_HASH_GRACE_BLOCKS
            ):
                # Хеш не прочитан (узел молчит) — придерживаем подтверждение.
                # Ждать вечно нельзя: платежи перестали бы подтверждаться
                # вовсе, поэтому после запаса подтверждаем с предупреждением.
                logger.warning(
                    "перевод %s: хеш блока %s не прочитан, подтверждение "
                    "придержано (подтверждений %s из %s)",
                    tx.tx_hash[:16],
                    tx.block_number,
                    confirmations,
                    invoice.confirmations_required,
                )
                tx.status = TransactionStatus.CONFIRMING
                continue
            if state is None:
                logger.error(
                    "перевод %s: хеш блока %s не читается уже %s подтверждений — "
                    "подтверждаю БЕЗ проверки реорга",
                    tx.tx_hash[:16],
                    tx.block_number,
                    confirmations,
                )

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

    async def _still_in_the_same_block(
        self, tx: Transaction, result: ConfirmResult
    ) -> bool | None:
        """Лежит ли перевод всё ещё в том же блоке.

        Три ответа, а не два, и это принципиально: `True` — блок на месте,
        `False` — блок заменён (перевод исчез), `None` — спросить не удалось.
        Смешать последние два нельзя: по `False` перевод откатывается,
        а по `None` — только придерживается подтверждение. Иначе сбой сети
        откатывал бы настоящие деньги, что дороже любой ошибки здесь.

        Сети без хеша блока (TON) не проверяются вовсе: там после финализации
        блоки не заменяются, и хранить нечего.
        """
        if tx.block_hash is None:
            return True
        try:
            current = await self._client.block_hash(tx.block_number)
        except ChainError as exc:
            logger.warning(
                "хеш блока %s не получен перед подтверждением: %s",
                tx.block_number,
                exc,
            )
            return None
        result.hashes_checked += 1
        if current is None:
            return None
        return current == tx.block_hash

    async def _revert(
        self,
        session: AsyncSession,
        tx: Transaction,
        *,
        reason: str,
        result: ConfirmResult,
        block_number: int | None = None,
    ) -> None:
        """Откатить перевод и сказать об этом мерчанту и владельцу сервиса.

        Один путь на два случая — «перевод откатился до подтверждения»
        и «перевод исчез после подтверждения»: последствия одинаковые,
        и разойтись в поведении им нельзя.
        """
        height = tx.block_number if block_number is None else block_number
        invoice = await revert_transaction(session, tx, reason=reason)
        result.transactions_reorged += 1
        if invoice is None:
            return
        merchant = await session.get(Merchant, invoice.merchant_id)
        address = await self._address_for(session, invoice)
        if merchant is None or address is None:
            return
        if await notify_payment_reverted(
            session,
            merchant=merchant,
            invoice=invoice,
            address=address,
            tx_hash=tx.tx_hash,
            reason=reason,
        ):
            result.notifications_queued += 1
        # И владельцу сервиса. Откат блока — самое дорогое событие из тихих:
        # мерчант уже мог выдать товар по прошлому уведомлению, и теперь товар
        # выдан, а денег нет. Продавец узнает об этом из своего уведомления,
        # но решение — отзывать товар или нет — часто требует разговора с ним.
        from invora.services.alerts import alert_owners_from_env

        await alert_owners_from_env(
            session,
            text=(
                f"{self._network}: откат блока на высоте {height}. "
                f"Инвойс #{invoice.id} («{merchant.title}») откатан, "
                "мерчанту отправлено событие payment.reverted. Товар "
                "мог быть уже выдан — стоит связаться с мерчантом"
            ),
            dedup_key=f"reorg:{self._network}:{height}",
        )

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
                await self._revert(
                    session,
                    tx,
                    reason=f"хеш блока {block_number} изменился",
                    result=result,
                    block_number=block_number,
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
