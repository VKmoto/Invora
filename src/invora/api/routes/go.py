"""Редирект в кошелёк: `GET /go/<токен>` отвечает 302 на схему кошелька.

Зачем — в `invora.core.go_links`. Здесь только HTTP-обвязка: разобрать токен,
проверить подпись и белую список схем, отдать `302`. Никаких страниц: страница
— это лишний экран, на котором покупатель может передумать, и мы уже решили,
что своих страниц оплаты не делаем.
"""

from __future__ import annotations

import logging

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import RedirectResponse

from invora.core.config import get_settings
from invora.core.go_links import GoLinkError, decode_target

logger = logging.getLogger(__name__)

router = APIRouter()


@router.get("/go/{token}", include_in_schema=False)
async def go(token: str, request: Request) -> RedirectResponse:
    """Увести в кошелёк по подписанной ссылке.

    Коды отказа выбраны так, чтобы их можно было отличить от опечатки в ссылке:
    404 — токен не наш (подпись не сходится), 400 — наш, но схема запрещена.
    Наружу отдаём короткие тексты, без подсказок для подбора.
    """
    secret = get_settings().secret_key
    try:
        target = decode_target(token, secret=secret)
    except GoLinkError as exc:
        logger.info("редирект отклонён (%s) с %s", exc, request.client.host if request.client else "?")
        raise HTTPException(status_code=404, detail="Ссылка недействительна") from exc
    logger.info("редирект в кошелёк: %s", target.split("?")[0][:40])
    return RedirectResponse(target, status_code=302)
