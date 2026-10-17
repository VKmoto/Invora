"""Маршруты работы с инвойсами."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Header, HTTPException, Query, Request, status
from sqlalchemy import func, select

from invora.api.deps import MerchantDep, SessionDep
from invora.api.schemas import InvoiceCreateRequest, InvoiceListResponse, InvoiceResponse
from invora.attribution.base import AttributionError
from invora.core.assets import UnknownAsset, get_asset, is_verified
from invora.core.money import MoneyError, to_raw
from invora.db.models import Invoice, Merchant, Wallet
from invora.services.billing import BillingError
from invora.services.invoices import (
    InvoiceError,
    cancel_invoice,
    confirmations_for,
    create_invoice,
)

router = APIRouter(prefix="/v1/invoices", tags=["invoices"])


def _public(invoice: Invoice, address: str, request: Request) -> InvoiceResponse:
    """Ответ по счёту, где адрес редиректа взят из САМОГО запроса.

    Почему из запроса, а не из настройки: ссылку откроет телефон покупателя,
    и вести она должна туда, где сервис реально доступен. Мерчант вызывает
    нас по своему домену (возможно, через свой прокси) — значит и редирект
    должен быть на этом домене. Явная настройка `public_base_url` остаётся
    приоритетом для тех, кто задаёт адрес осознанно: `api_base_url` учитывает
    и её, и запрос.
    """
    from invora.api.landing import api_base_url
    from invora.core.config import get_settings

    settings = get_settings()
    return InvoiceResponse.from_invoice(
        invoice,
        address,
        base_url=api_base_url(settings, request),
        secret=settings.secret_key,
    )


async def _resolve_wallet(session, merchant: Merchant, network: str, symbol: str) -> Wallet:
    result = await session.execute(
        select(Wallet)
        .where(
            Wallet.merchant_id == merchant.id,
            Wallet.network == network,
            Wallet.asset == symbol,
            Wallet.is_active.is_(True),
        )
        .order_by(Wallet.id)
        .limit(1)
    )
    wallet = result.scalars().first()
    if wallet is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={
                "code": "wallet_not_found",
                "message": (
                    f"у мерчанта нет активного кошелька для {network}:{symbol}. "
                    "Добавьте кошелёк в боте."
                ),
            },
        )
    return wallet


@router.post("", status_code=status.HTTP_201_CREATED, response_model=InvoiceResponse)
async def create_invoice_endpoint(
    payload: InvoiceCreateRequest,
    request: Request,
    session: SessionDep,
    merchant: MerchantDep,
    idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
) -> InvoiceResponse:
    """Создать инвойс.

    Сумма в ответе содержит уникальный хвост — платить нужно ровно её,
    иначе платёж не будет сопоставлен автоматически.
    """
    settings = request.app.state.settings

    try:
        asset = get_asset(payload.network, payload.asset)
    except UnknownAsset as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={"code": "unknown_asset", "message": str(exc)},
        ) from exc

    if not is_verified(asset):
        # Непроверенный контракт = риск принять фейковый токен за настоящий.
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={
                "code": "asset_not_verified",
                "message": f"актив {asset.key} ещё не проверен и не может использоваться",
            },
        )

    if payload.currency_fiat and payload.amount_fiat is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={
                "code": "fx_not_supported",
                "message": "конвертация фиата в крипту ещё не реализована: "
                "передайте amount в единицах актива",
            },
        )

    wallet = await _resolve_wallet(session, merchant, asset.network, asset.symbol)

    try:
        base_raw = to_raw(payload.amount, asset.decimals)
    except MoneyError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={"code": "invalid_amount", "message": str(exc)},
        ) from exc

    if base_raw <= 0:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={
                "code": "amount_too_small",
                "message": f"сумма меньше минимальной единицы {asset.symbol} "
                f"({asset.decimals} знаков после запятой)",
            },
        )

    confirmations = confirmations_for(settings, asset)

    try:
        invoice, _, _created = await create_invoice(
            session,
            merchant=merchant,
            wallet=wallet,
            asset=asset,
            amount_base_raw=base_raw,
            confirmations_required=confirmations,
            ttl_seconds=payload.ttl_seconds or settings.invoice_ttl_seconds,
            tolerance_bps=(
                payload.tolerance_bps
                if payload.tolerance_bps is not None
                else settings.default_tolerance_bps
            ),
            currency_fiat=payload.currency_fiat,
            amount_fiat=(
                to_raw(payload.amount_fiat, 2) if payload.amount_fiat is not None else None
            ),
            idempotency_key=idempotency_key,
        )
    except BillingError as exc:
        # Тарифный отказ — это НЕ поломка сервера, и отдавать 500 нельзя:
        # интеграция мерчанта увидит пятисотку, будет искать ошибку у себя
        # и никогда не узнает, что нужно просто пополнить баланс.
        # 402 «требуется оплата» — самый честный код для этого случая.
        raise HTTPException(
            status_code=status.HTTP_402_PAYMENT_REQUIRED,
            detail={"code": "quota_exhausted", "message": str(exc)},
        ) from exc
    except AttributionError as exc:
        # Ёмкость уникальных сумм исчерпана — это временная нехватка ресурса,
        # а не ошибка клиента.
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail={"code": "allocation_exhausted", "message": str(exc)},
        ) from exc

    # АДРЕС БЕРЁТСЯ ИЗ СЧЁТА, А НЕ ИЗ ВЫБРАННОГО СЕЙЧАС КОШЕЛЬКА. При повторе
    # с тем же `Idempotency-Key` возвращается прежний счёт, и адрес обязан быть
    # тем же, что был в нём: за время между запросами кошелёк могли отключить
    # или заменить, и клиент получил бы адрес, которого в счёте нет. Это не
    # теория: кошелёк отключается в боте одной кнопкой, а клиент повторит
    # запрос как раз тогда, когда ответ не дошёл.
    address = await _address_of_invoice(session, invoice) or wallet.address
    return _public(invoice, address, request)


async def _address_of_invoice(session, invoice: Invoice) -> str | None:  # noqa: ANN001
    """Адрес кошелька, к которому привязан счёт.

    None означает, что кошелька в базе уже нет (удалён вручную). Тогда
    вызывающий сам решает, чем подстраховаться: отдавать счёт без адреса
    нельзя — платить будет некуда.
    """
    return await session.scalar(
        select(Wallet.address).where(Wallet.id == invoice.wallet_id)
    )


@router.get("/{public_id}", response_model=InvoiceResponse)
async def get_invoice_endpoint(
    public_id: str, request: Request, session: SessionDep, merchant: MerchantDep
) -> InvoiceResponse:
    result = await session.execute(
        select(Invoice, Wallet.address)
        .join(Wallet, Wallet.id == Invoice.wallet_id)
        .where(Invoice.public_id == public_id, Invoice.merchant_id == merchant.id)
    )
    row = result.first()
    if row is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"code": "invoice_not_found", "message": "инвойс не найден"},
        )
    invoice, address = row
    return _public(invoice, address, request)


@router.post("/{public_id}/cancel", response_model=InvoiceResponse)
async def cancel_invoice_endpoint(
    public_id: str, request: Request, session: SessionDep, merchant: MerchantDep
) -> InvoiceResponse:
    """Отменить счёт: он перестаёт ждать оплату, а занятая сумма освобождается.

    ЗАЧЕМ ЭТО В API, А НЕ ТОЛЬКО В БОТЕ. Ошибку в сумме заказа замечает
    сервер бота — он же и создавал счёт. Заставлять владельца бота идти
    в панель и нажимать кнопку значит оставить в интеграции дыру: счёт
    с ошибочной суммой продолжал бы занимать уникальный хвост до истечения
    срока. Повторная отмена отвечает 200: клиент, у которого оборвалась
    связь на ответе, повторит запрос, и 409 за собственное действие был бы
    странным ответом.
    """
    result = await session.execute(
        select(Invoice, Wallet.address)
        .join(Wallet, Wallet.id == Invoice.wallet_id)
        .where(Invoice.public_id == public_id, Invoice.merchant_id == merchant.id)
    )
    row = result.first()
    if row is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"code": "invoice_not_found", "message": "инвойс не найден"},
        )
    invoice, address = row
    try:
        await cancel_invoice(session, invoice)
    except InvoiceError as exc:
        # 409: состояние счёта не позволяет действие. Это не ошибка клиента
        # в запросе и не поломка сервера — пересказываем причину как есть.
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={"code": "invoice_not_cancellable", "message": str(exc)},
        ) from exc
    return _public(invoice, address, request)


@router.get("", response_model=InvoiceListResponse)
async def list_invoices_endpoint(
    request: Request,
    session: SessionDep,
    merchant: MerchantDep,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
    invoice_status: Annotated[str | None, Query(alias="status")] = None,
) -> InvoiceListResponse:
    conditions = [Invoice.merchant_id == merchant.id]
    if invoice_status:
        conditions.append(Invoice.status == invoice_status)

    total = await session.scalar(select(func.count(Invoice.id)).where(*conditions)) or 0
    result = await session.execute(
        select(Invoice, Wallet.address)
        .join(Wallet, Wallet.id == Invoice.wallet_id)
        .where(*conditions)
        .order_by(Invoice.id.desc())
        .limit(limit)
        .offset(offset)
    )
    items = [
        _public(invoice, address, request) for invoice, address in result.all()
    ]
    return InvoiceListResponse(items=items, total=total)
