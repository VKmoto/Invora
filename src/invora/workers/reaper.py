"""Уборщик: закрывает просроченные инвойсы.

Пока инвойс активен, его уникальная сумма занята на кошельке. Если
просроченные инвойсы не закрывать, свободные хвосты кончатся при живом
трафике — атрибуция перестанет работать, и создание инвойсов начнёт
возвращать `allocation_exhausted`.

Инвойсы с частичной оплатой закрываются с задержкой: деньги уже пришли,
и мгновенно терять связь с платежом нельзя.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import and_, or_, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from invora.db.models import Invoice, InvoiceStatus, Merchant, Wallet, utcnow
from invora.services.invoices import transition
from invora.services.webhooks import notify_invoice_expired

logger = logging.getLogger(__name__)


@dataclass
class ReapResult:
    scanned: int = 0
    expired: int = 0
    notified: int = 0


class InvoiceReaper:
    def __init__(
        self,
        *,
        session_factory: async_sessionmaker[AsyncSession],
        partial_grace_seconds: int = 86_400,
        batch_size: int = 100,
    ) -> None:
        self._session_factory = session_factory
        self._partial_grace_seconds = partial_grace_seconds
        self._batch_size = batch_size

    def _due_condition(self, now: datetime) -> object:
        partial_deadline = now - timedelta(seconds=self._partial_grace_seconds)
        return or_(
            # Неоплаченный инвойс закрывается сразу по истечении срока.
            and_(
                Invoice.status == InvoiceStatus.PENDING,
                Invoice.received_raw == 0,
                Invoice.expires_at <= now,
            ),
            # Частично оплаченный — только после льготного периода.
            and_(
                Invoice.status == InvoiceStatus.PARTIAL,
                Invoice.expires_at <= partial_deadline,
            ),
        )

    async def run_once(self, now: datetime | None = None) -> ReapResult:
        result = ReapResult()
        async with self._session_factory() as session:
            current = now or utcnow()
            statement = (
                select(Invoice)
                .where(self._due_condition(current))
                .order_by(Invoice.expires_at)
                .limit(self._batch_size)
            )
            invoices = list((await session.execute(statement)).scalars().all())
            result.scanned = len(invoices)

            for invoice in invoices:
                await transition(
                    session, invoice, InvoiceStatus.EXPIRED, reason="истёк срок оплаты"
                )
                result.expired += 1

                merchant = await session.get(Merchant, invoice.merchant_id)
                address = await session.scalar(
                    select(Wallet.address).where(Wallet.id == invoice.wallet_id)
                )
                if merchant is None or address is None:
                    continue
                if await notify_invoice_expired(
                    session, merchant=merchant, invoice=invoice, address=address
                ):
                    result.notified += 1

            await session.commit()
            if result.expired:
                logger.info("закрыто просроченных инвойсов: %s", result.expired)
            return result
