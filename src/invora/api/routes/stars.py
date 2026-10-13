"""Учёт платежей в Telegram Stars.

Это не платёжный рельс: выпустить Stars-инвойс может только сам бот мерчанта.
Здесь мы принимаем уже случившийся платёж, чтобы он попал в общий ledger
и статистику.
"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, HTTPException, Query, status
from sqlalchemy import func, select

from invora.api.deps import MerchantDep, SessionDep
from invora.api.schemas_stars import (
    StarsPaymentCreated,
    StarsPaymentList,
    StarsPaymentRequest,
    StarsPaymentResponse,
    StarsRefundRequest,
)
from invora.db.models import StarsPayment
from invora.services.stars import (
    StarsError,
    StarsPaymentInput,
    list_payments,
    mark_refunded,
    record_payment,
    stars_totals,
)

router = APIRouter(prefix="/v1/stars", tags=["stars"])


@router.post(
    "/payments",
    response_model=StarsPaymentCreated,
    summary="Учесть платёж в звёздах",
)
async def record_payment_endpoint(
    payload: StarsPaymentRequest,
    session: SessionDep,
    merchant: MerchantDep,
) -> StarsPaymentCreated:
    """Принять `successful_payment` из бота мерчанта.

    Идемпотентно по `telegram_payment_charge_id`: повторная отправка того же
    события не создаёт второй записи и не задваивает выручку. Признак указан
    в поле `created` — статус ответа намеренно всегда 200, чтобы повтор
    не выглядел для вызывающего как ошибка.
    """
    try:
        payment, created = await record_payment(
            session,
            merchant,
            StarsPaymentInput(
                telegram_payment_charge_id=payload.telegram_payment_charge_id,
                amount=payload.amount,
                currency=payload.currency,
                provider_payment_charge_id=payload.provider_payment_charge_id,
                payload=payload.payload,
                telegram_user_id=payload.telegram_user_id,
                paid_at=payload.paid_at,
            ),
        )
    except StarsError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={"code": "stars_rejected", "message": str(exc)},
        ) from exc

    return StarsPaymentCreated(
        created=created, payment=StarsPaymentResponse.from_payment(payment)
    )


@router.post(
    "/refunds",
    response_model=StarsPaymentResponse,
    summary="Отметить возврат звёзд",
)
async def refund_endpoint(
    payload: StarsRefundRequest,
    session: SessionDep,
    merchant: MerchantDep,
) -> StarsPaymentResponse:
    """Отметить возврат.

    Telegram умеет возвращать звёзды, поэтому возврат — штатное событие.
    Без его учёта выручка в статистике осталась бы завышенной.
    """
    try:
        payment = await mark_refunded(
            session, merchant, payload.telegram_payment_charge_id
        )
    except StarsError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"code": "stars_payment_not_found", "message": str(exc)},
        ) from exc
    return StarsPaymentResponse.from_payment(payment)


@router.get(
    "/payments",
    response_model=StarsPaymentList,
    summary="Список учтённых платежей в звёздах",
)
async def list_payments_endpoint(
    session: SessionDep,
    merchant: MerchantDep,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> StarsPaymentList:
    total = await session.scalar(
        select(func.count(StarsPayment.id)).where(
            StarsPayment.merchant_id == merchant.id
        )
    )
    payments = await list_payments(session, merchant, limit=limit)
    totals = await stars_totals(session, merchant)
    return StarsPaymentList(
        items=[StarsPaymentResponse.from_payment(item) for item in payments],
        total=total or 0,
        net_stars=totals["net_stars"],
        gross_stars=totals["gross_stars"],
        refunded_stars=totals["refunded_stars"],
    )
