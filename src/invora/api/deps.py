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


def _client_ip(request: Request) -> str:
    """IP клиента для лимита неудачных авторизаций.

    Заголовкам вида `X-Forwarded-For` не доверяем: их подставляет клиент,
    и лимит обходился бы сменой одной строки. На Amvera запрос приходит
    от прокси, но подделывать `request.client` он не даёт.
    """
    if request.client and request.client.host:
        return request.client.host
    return "unknown"


def _rate_limited(decision, *, limit: int, scope: str) -> HTTPException:
    # Retry-After округляется вверх: отправить раньше срока значит получить
    # ещё один отказ и зря потратить попытку.
    retry_after = int(decision.retry_after) + 1
    return HTTPException(
        status_code=status.HTTP_429_TOO_MANY_REQUESTS,
        detail={
            "code": "rate_limited",
            "message": f"превышен лимит {limit} запросов в минуту ({scope})",
        },
        headers={
            "Retry-After": str(retry_after),
            "X-RateLimit-Limit": str(limit),
            "X-RateLimit-Remaining": "0",
        },
    )


def _record_auth_failure(request: Request) -> None:
    limiter = getattr(request.app.state, "auth_failure_limiter", None)
    if limiter is None:
        return
    limiter.record(f"ip:{_client_ip(request)}")


async def get_merchant(
    request: Request,
    session: SessionDep,
    authorization: Annotated[str | None, Header()] = None,
    x_api_key: Annotated[str | None, Header(alias="X-API-Key")] = None,
) -> Merchant:
    """Аутентифицировать мерчанта и применить лимиты.

    Все причины отказа дают один и тот же ответ: разделять «ключа нет»
    и «ключ неверен» значит помогать перебору.

    Лимитов два, и они про разное:
      * неудачные авторизации с одного IP — чтобы перебор ключа был заметен
        и бесполезен;
      * запросы по конкретному ключу — чтобы утёкший ключ не позволял
        бесконечно создавать инвойсы и забивать очередь вебхуков.
    """
    failure_limiter = getattr(request.app.state, "auth_failure_limiter", None)
    if failure_limiter is not None:
        peeked = failure_limiter.peek(f"ip:{_client_ip(request)}")
        if not peeked.allowed:
            raise _rate_limited(
                peeked, limit=failure_limiter.limit, scope="неудачные авторизации"
            )

    api_key = _extract_api_key(authorization, x_api_key)
    if not api_key:
        _record_auth_failure(request)
        raise UNAUTHORIZED

    result = await session.execute(
        select(ApiKey).where(
            ApiKey.key_hash == hash_api_key(api_key),
            ApiKey.revoked_at.is_(None),
        )
    )
    stored = result.scalar_one_or_none()
    if stored is None:
        _record_auth_failure(request)
        raise UNAUTHORIZED

    merchant = await session.get(Merchant, stored.merchant_id)
    if merchant is None:
        _record_auth_failure(request)
        raise UNAUTHORIZED
    if merchant.status is not MerchantStatus.ACTIVE:
        # «Ожидает проверки» — отдельный ответ, а не общий «неактивен».
        # Мерчант должен понимать разницу: его не отвергли и не заблокировали,
        # а ещё не проверили. Иначе он полезет читать документацию про
        # подписку и статусы вместо того, чтобы просто подождать.
        if merchant.status is MerchantStatus.PENDING:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail={
                    "code": "merchant_pending",
                    "message": "заявка на проверке: доступ к счетам откроется "
                    "после одобрения владельцем сервиса",
                },
            )
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={
                "code": "merchant_inactive",
                "message": f"аккаунт в статусе {merchant.status.value}: "
                "создание инвойсов недоступно",
            },
        )

    limiter = getattr(request.app.state, "rate_limiter", None)
    if limiter is not None:
        decision = limiter.record(f"key:{stored.key_hash}")
        if not decision.allowed:
            raise _rate_limited(decision, limit=limiter.limit, scope="API-ключ")

    stored.last_used_at = datetime.now(timezone.utc)
    return merchant


MerchantDep = Annotated[Merchant, Depends(get_merchant)]
