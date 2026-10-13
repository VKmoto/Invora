"""Наблюдение за доставкой вебхуков и повторная отправка.

Раздел закрывает реальную дыру: идемпотентность держится на уникальном
индексе, поэтому второе уведомление о том же событии поставить нельзя. Если
вебхук мерчанта лежал час, его уведомления о платежах провалились навсегда —
без возможности повторить их пришлось бы сверять инвойсы вручную.
"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, HTTPException, Query, status

from invora.api.deps import MerchantDep, SessionDep
from invora.api.schemas_webhooks import (
    DeliveryList,
    DeliveryResendResponse,
    DeliveryResponse,
)
from invora.db.models import DeliveryStatus
from invora.services.webhooks import (
    WebhookError,
    count_failed_deliveries,
    list_deliveries,
    requeue_delivery,
)

router = APIRouter(prefix="/v1/webhooks", tags=["webhooks"])


def _parse_status(raw: str | None) -> DeliveryStatus | None:
    if raw is None or not raw.strip():
        return None
    try:
        return DeliveryStatus(raw.strip().lower())
    except ValueError as exc:
        allowed = ", ".join(item.value for item in DeliveryStatus)
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={
                "code": "invalid_status",
                "message": f"неизвестный статус {raw!r}. Допустимые: {allowed}",
            },
        ) from exc


@router.get(
    "/deliveries",
    response_model=DeliveryList,
    summary="История доставки вебхуков",
)
async def list_deliveries_endpoint(
    session: SessionDep,
    merchant: MerchantDep,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    delivery_status: Annotated[str | None, Query(alias="status")] = None,
) -> DeliveryList:
    resolved = _parse_status(delivery_status)
    deliveries = await list_deliveries(
        session, merchant, limit=limit, status=resolved
    )
    return DeliveryList(
        items=[DeliveryResponse.from_delivery(item) for item in deliveries],
        total=len(deliveries),
        failed=await count_failed_deliveries(session, merchant),
    )


@router.post(
    "/deliveries/{delivery_id}/resend",
    response_model=DeliveryResendResponse,
    summary="Повторить проваленную доставку",
)
async def resend_delivery_endpoint(
    delivery_id: int,
    session: SessionDep,
    merchant: MerchantDep,
) -> DeliveryResendResponse:
    """Поставить проваленное событие в очередь заново.

    Повторяется та же строка, а не создаётся новая: уникальный индекс по
    `(merchant_id, dedup_key)` не дал бы вставить вторую, и событие потерялось
    бы. Доставленное повторять нельзя — получатель увидел бы дубль.
    """
    try:
        delivery = await requeue_delivery(session, merchant, delivery_id)
    except WebhookError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={"code": "delivery_not_requeueable", "message": str(exc)},
        ) from exc

    return DeliveryResendResponse(
        delivery=DeliveryResponse.from_delivery(delivery),
        message="доставка поставлена в очередь заново",
    )
