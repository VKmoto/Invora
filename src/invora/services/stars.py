"""Учёт платежей в Telegram Stars.

Stars **нельзя** провести через наш шлюз: `sendInvoice` с `currency=XTR`
работает только с токеном самого бота, а получать чужие токены нельзя —
это передача полного контроля над ботом. Поэтому здесь Invora не платёжный
рельс, а учётный слой:

1. бот мерчанта сам вызывает `sendInvoice` и получает `successful_payment`;
2. SDK-хелпер присылает событие нам;
3. мы пишем его в ledger, считаем в общей статистике и отдаём вебхук.

Смысл в едином учёте: владелец бота видит выручку в крипте и в звёздах
в одном месте, а возвраты не теряются.

Звёзды не складываются с криптой: у них нет ни адреса, ни десятичных,
ни подтверждений, и `invoice_public_id` здесь — только ссылка для отчётности.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from invora.db.models import Invoice, Merchant, StarsPayment, utcnow
from invora.services.webhooks import enqueue

logger = logging.getLogger(__name__)

EVENT_STARS_PAYMENT = "stars.payment"
EVENT_STARS_REFUNDED = "stars.refunded"

STARS_CURRENCY = "XTR"
#: Разумный предел: защищает от мусора в поле количества звёзд.
MAX_STARS_PER_PAYMENT = 1_000_000


class StarsError(Exception):
    """Платёж в звёздах не принят. Причина понятна вызывающему."""


@dataclass(frozen=True, slots=True)
class StarsPaymentInput:
    telegram_payment_charge_id: str
    amount: int
    currency: str = STARS_CURRENCY
    provider_payment_charge_id: str | None = None
    payload: str | None = None
    telegram_user_id: int | None = None
    paid_at: datetime | None = None
    raw: dict | None = None


def build_stars_payload(payment: StarsPayment) -> dict:
    """Тело вебхука. Даты — строками: `datetime` в JSON не сериализуется."""
    return {
        "payment_id": payment.id,
        "telegram_payment_charge_id": payment.telegram_payment_charge_id,
        "provider_payment_charge_id": payment.provider_payment_charge_id,
        "amount": payment.amount,
        "currency": payment.currency,
        "payload": payment.payload,
        "invoice_id": payment.invoice_public_id,
        "telegram_user_id": payment.telegram_user_id,
        "refunded": payment.refunded,
        "paid_at": payment.paid_at.isoformat() if payment.paid_at else None,
        "refunded_at": payment.refunded_at.isoformat() if payment.refunded_at else None,
    }


def _validate(data: StarsPaymentInput) -> None:
    if not data.telegram_payment_charge_id or not data.telegram_payment_charge_id.strip():
        raise StarsError("telegram_payment_charge_id обязателен")
    if data.currency != STARS_CURRENCY:
        raise StarsError(
            f"поддерживается только {STARS_CURRENCY}, получено {data.currency!r}"
        )
    if data.amount <= 0:
        raise StarsError(f"количество звёзд должно быть положительным: {data.amount}")
    if data.amount > MAX_STARS_PER_PAYMENT:
        raise StarsError(
            f"количество звёзд {data.amount} больше разумного предела "
            f"{MAX_STARS_PER_PAYMENT}"
        )


async def find_payment(
    session: AsyncSession, merchant: Merchant, charge_id: str
) -> StarsPayment | None:
    result = await session.execute(
        select(StarsPayment).where(
            StarsPayment.merchant_id == merchant.id,
            StarsPayment.telegram_payment_charge_id == charge_id,
        )
    )
    return result.scalar_one_or_none()


async def _resolve_invoice_reference(
    session: AsyncSession, merchant: Merchant, payload: str | None
) -> str | None:
    """Связать платёж с нашим инвойсом, если мерчант передал его public_id.

    Только ссылка: зачислять звёзды в сумму криптоинвойса нельзя, это разные
    активы с разной точностью.
    """
    if not payload:
        return None
    found = await session.scalar(
        select(Invoice.public_id).where(
            Invoice.merchant_id == merchant.id,
            Invoice.public_id == payload.strip(),
        )
    )
    return found


async def record_payment(
    session: AsyncSession, merchant: Merchant, data: StarsPaymentInput
) -> tuple[StarsPayment, bool]:
    """Учесть платёж. Возвращает (платёж, создан).

    Идемпотентность по `telegram_payment_charge_id`: бот мерчанта может
    прислать одно и то же событие повторно (сеть, рестарт), и второе
    зачисление было бы двойным учётом выручки.
    """
    _validate(data)
    charge_id = data.telegram_payment_charge_id.strip()

    existing = await find_payment(session, merchant, charge_id)
    if existing is not None:
        logger.debug("платёж %s уже учтён мерчантом %s", charge_id, merchant.id)
        return existing, False

    payment = StarsPayment(
        merchant_id=merchant.id,
        telegram_payment_charge_id=charge_id,
        provider_payment_charge_id=data.provider_payment_charge_id,
        amount=data.amount,
        currency=data.currency,
        payload=data.payload,
        invoice_public_id=await _resolve_invoice_reference(session, merchant, data.payload),
        telegram_user_id=data.telegram_user_id,
        paid_at=data.paid_at or utcnow(),
        raw=data.raw,
    )
    try:
        # SAVEPOINT: конфликт уникального индекса не должен убивать транзакцию.
        async with session.begin_nested():
            session.add(payment)
            await session.flush()
    except IntegrityError:
        # Гонка: параллельный запрос успел записать тот же платёж.
        found = await find_payment(session, merchant, charge_id)
        if found is None:
            raise
        return found, False

    await session.flush()
    await enqueue(
        session,
        merchant=merchant,
        event_type=EVENT_STARS_PAYMENT,
        payload=build_stars_payload(payment),
        dedup_key=f"stars:{payment.id}:{EVENT_STARS_PAYMENT}",
    )
    logger.info(
        "мерчант %s: учтён платёж %s звёзд (charge %s)",
        merchant.id,
        payment.amount,
        charge_id,
    )
    return payment, True


async def mark_refunded(
    session: AsyncSession, merchant: Merchant, charge_id: str
) -> StarsPayment:
    """Отметить возврат звёзд.

    Telegram умеет возвращать звёзды, поэтому возврат — штатное событие,
    а не исключение. Без его учёта выручка в статистике осталась бы завышенной.
    """
    payment = await find_payment(session, merchant, charge_id.strip())
    if payment is None:
        raise StarsError(f"платёж {charge_id} не найден")

    if payment.refunded:
        return payment

    payment.refunded = True
    payment.refunded_at = utcnow()
    await session.flush()
    await enqueue(
        session,
        merchant=merchant,
        event_type=EVENT_STARS_REFUNDED,
        payload=build_stars_payload(payment),
        dedup_key=f"stars:{payment.id}:{EVENT_STARS_REFUNDED}",
    )
    logger.info("мерчант %s: возврат платежа %s", merchant.id, charge_id)
    return payment


async def list_payments(
    session: AsyncSession, merchant: Merchant, *, limit: int = 20
) -> list[StarsPayment]:
    result = await session.execute(
        select(StarsPayment)
        .where(StarsPayment.merchant_id == merchant.id)
        .order_by(StarsPayment.id.desc())
        .limit(limit)
    )
    return list(result.scalars().all())


async def stars_totals(session: AsyncSession, merchant: Merchant) -> dict[str, int]:
    """Итоги по звёздам. Считаются в Python: звёзды малы, но правило одно."""
    rows = (
        await session.execute(
            select(StarsPayment.amount, StarsPayment.refunded).where(
                StarsPayment.merchant_id == merchant.id
            )
        )
    ).all()

    paid = sum(amount for amount, refunded in rows if not refunded)
    refunded = sum(amount for amount, refunded in rows if refunded)
    return {
        "payments": sum(1 for _, refunded in rows if not refunded),
        #: Что осталось после возвратов.
        "net_stars": paid,
        #: Всего получено за всё время, включая возвращённое.
        "gross_stars": paid + refunded,
        "refunded_count": sum(1 for _, refunded in rows if refunded),
        "refunded_stars": refunded,
    }
