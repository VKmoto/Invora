"""Зависимости FastAPI: сессия БД и аутентификация мерчанта по API-ключу."""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import datetime, timezone
from typing import Annotated

from fastapi import Depends, Header, HTTPException, Request, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from invora.core.security import hash_api_key
from invora.db.models import ApiKey, Merchant, MerchantStatus

UNAUTHORIZED = HTTPException(
    status_code=status.HTTP_401_UNAUTHORIZED,
    detail={
        "code": "unauthorized",
        "message": "API-ключ отсутствует, неверен или отозван",
    },
    headers={"WWW-Authenticate": "Bearer"},
)


async def get_session(request: Request) -> AsyncIterator[AsyncSession]:
    """Сессия на время запроса.

    Транзакция коммитится только при нормальном завершении обработчика:
    если маршрут поднял HTTPException, частично сделанная работа откатывается
    и не оставляет мусора в БД.
    """
    factory = request.app.state.session_factory
    async with factory() as session:
        try:
            yield session
            await session.commit()
        except Exception:
            await session.rollback()
            raise


SessionDep = Annotated[AsyncSession, Depends(get_session)]


def _extract_api_key(
    authorization: str | None,
    x_api_key: str | None,
) -> str | None:
    if x_api_key and x_api_key.strip():
        return x_api_key.strip()
    if authorization:
        scheme, _, token = authorization.partition(" ")
        if scheme.lower() == "bearer" and token.strip():
            return token.strip()
    return None


async def get_merchant(
    session: SessionDep,
    authorization: Annotated[str | None, Header()] = None,
    x_api_key: Annotated[str | None, Header(alias="X-API-Key")] = None,
) -> Merchant:
    """Аутентифицировать мерчанта.

    Все причины отказа намеренно дают один и тот же ответ: разделять
    «ключа нет» и «ключ неверен» значит помогать перебору.
    """
    api_key = _extract_api_key(authorization, x_api_key)
    if not api_key:
        raise UNAUTHORIZED

    result = await session.execute(
        select(ApiKey).where(
            ApiKey.key_hash == hash_api_key(api_key),
            ApiKey.revoked_at.is_(None),
        )
    )
    stored = result.scalar_one_or_none()
    if stored is None:
        raise UNAUTHORIZED

    merchant = await session.get(Merchant, stored.merchant_id)
    if merchant is None:
        raise UNAUTHORIZED
    if merchant.status is not MerchantStatus.ACTIVE:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={
                "code": "merchant_inactive",
                "message": f"аккаунт в статусе {merchant.status.value}: "
                "создание инвойсов недоступно",
            },
        )

    stored.last_used_at = datetime.now(timezone.utc)
    return merchant


MerchantDep = Annotated[Merchant, Depends(get_merchant)]
