"""Доставка вебхуков: подпись, защита от SSRF, повторы с экспоненциальной задержкой.

Правила повторов:
  * повторяем ТОЛЬКО при сетевой ошибке, таймауте, 5xx и 429;
  * 4xx не повторяем: клиент ответил осознанно, и три повторных запроса
    только создадут ему мусор;
  * URL перепроверяется на SSRF перед каждой попыткой — DNS между попытками
    может измениться.

Все внешние эффекты (транспорт, сон, резолвер) инъектируются, поэтому
диспетчер тестируется без сети и без реальных задержек.
"""

from __future__ import annotations

import asyncio
import json
import random
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

import httpx

from invora.core.security import sign_webhook
from invora.i18n import language, t
from invora.webhooks.ssrf import Resolver, WebhookUrlRejected, validate_webhook_url

Sleeper = Callable[[float], Awaitable[None]]

#: Статусы, при которых имеет смысл повторить запрос.
RETRYABLE_STATUSES = frozenset({429, 500, 502, 503, 504})


def _error(key: str, language_code: str | None, **values: object) -> str:
    """Текст ошибки доставки на языке получателя.

    Отдельной функцией, а не `with language(...)` вокруг всего цикла: оборачивать
    пришлось бы десятки строк с сетью внутри, а язык нужен ровно в четырёх
    местах, где собирается текст.
    """
    with language(language_code):
        return t(key, **values)


@dataclass(frozen=True, slots=True)
class DeliveryResult:
    ok: bool
    attempts: int
    status_code: int | None = None
    error: str | None = None
    response_snippet: str | None = None
    delivery_id: str = ""
    #: Имеет ли смысл повторить попытку позже. Нужен воркеру очереди: он решает
    #: по этому флагу, ставить ли следующий заход, а не разбирает текст ошибки.
    retryable: bool = False
    #: Подпись последней попытки — для разбора жалоб «подпись не сходится».
    signature: str | None = None

    @property
    def should_mark_failed(self) -> bool:
        """Исчерпаны ли попытки и нужно ли звать мерчанта."""
        return not self.ok


class WebhookDispatcher:
    def __init__(
        self,
        *,
        timeout: float = 5.0,
        max_attempts: int = 3,
        max_response_bytes: int = 65536,
        backoff_base: float = 2.0,
        backoff_factor: float = 5.0,
        allow_local_targets: bool = False,
        transport: httpx.AsyncBaseTransport | None = None,
        sleeper: Sleeper | None = None,
        resolver: Resolver | None = None,
        rng: random.Random | None = None,
    ) -> None:
        if max_attempts < 1:
            raise ValueError("max_attempts должен быть не меньше 1")
        self._timeout = timeout
        self._max_attempts = max_attempts
        self._max_response_bytes = max_response_bytes
        self._backoff_base = backoff_base
        self._backoff_factor = backoff_factor
        #: Режим разработки: http и локальная сеть как цель вебхука.
        #: В проде запрещён — preflight не даст запуститься.
        self._allow_local_targets = allow_local_targets
        self._transport = transport
        self._sleeper = sleeper or asyncio.sleep
        self._resolver = resolver
        self._rng = rng or random.Random()

    def build_envelope(self, event_type: str, data: dict) -> bytes:
        """Тело вебхука. Сериализация детерминирована — иначе подпись не сойдётся."""
        return json.dumps(
            {"event": event_type, "data": data},
            separators=(",", ":"),
            ensure_ascii=False,
            sort_keys=True,
        ).encode("utf-8")

    def backoff_delay(self, attempt: int) -> float:
        """Задержка перед попыткой `attempt` (нумерация с 1) с разбросом ±20 %.

        Разброс обязателен: без него все воркеры бьют по упавшему получателю
        синхронно и добивают его. Метод публичный — его же использует воркер
        очереди, который планирует повторные заходы сам.
        """
        base = self._backoff_base * (self._backoff_factor ** max(0, attempt - 1))
        jitter = base * 0.2
        return max(0.0, base + self._rng.uniform(-jitter, jitter))

    @staticmethod
    def _is_retryable_status(status_code: int) -> bool:
        return status_code in RETRYABLE_STATUSES or status_code >= 500

    async def _read_capped(self, response: httpx.Response) -> str:
        """Прочитать тело ответа, не позволяя получателю забить нашу память."""
        chunks: list[bytes] = []
        total = 0
        async for chunk in response.aiter_bytes():
            remaining = self._max_response_bytes - total
            if remaining <= 0:
                break
            chunks.append(chunk[:remaining])
            total += min(len(chunk), remaining)
        return b"".join(chunks).decode("utf-8", errors="replace")

    async def deliver(
        self,
        *,
        url: str,
        secret: str,
        event_type: str,
        data: dict,
        delivery_id: str | None = None,
        language_code: str | None = None,
    ) -> DeliveryResult:
        """Доставить событие.

        `language_code` — язык получателя для текста ошибки. Он нужен потому,
        что ошибка не отправляется сразу, а ЗАПИСЫВАЕТСЯ в доставку и потом
        показывается: в пульте и в уведомлении мерчанту. Запись на языке
        запуска процесса осталась бы такой навсегда — перевести её позже
        нельзя, текст уже сохранён.
        """
        body = self.build_envelope(event_type, data)
        # КЛЮЧ ИДЕМПОТЕНТНОСТИ ДОСТАВКИ. По умолчанию случайный — для разового
        # вызова. Очередь передаёт свой, ПОСТОЯННЫЙ: получатель, который
        # отсекает повторы по заголовку `X-Invora-Delivery`, обязан видеть один
        # и тот же ключ во всех попытках ОДНОЙ доставки. Со случайным ключом
        # каждая попытка выглядела новым событием, то есть обещание «повтор
        # не придёт дважды как новое» не выполнялось.
        delivery_key = delivery_id or uuid.uuid4().hex

        last_error: str | None = None
        last_status: int | None = None
        last_snippet: str | None = None
        signature_header: str | None = None

        for attempt in range(1, self._max_attempts + 1):
            if attempt > 1:
                await self._sleeper(self.backoff_delay(attempt - 1))
            try:
                await validate_webhook_url(
                    url,
                    resolver=self._resolver,
                    allow_local=self._allow_local_targets,
                )
            except WebhookUrlRejected as exc:
                # URL отвергнут — повторять бессмысленно и опасно.
                return DeliveryResult(
                    ok=False,
                    attempts=attempt,
                    error=_error("hook.error.url", language_code, reason=exc),
                    delivery_id=delivery_key,
                )

            # Подпись считается на каждую попытку: timestamp внутри неё делает
            # подпись одноразовой, и переиспользовать её между попытками нельзя.
            signature_header = sign_webhook(secret, body)
            headers = {
                "Content-Type": "application/json; charset=utf-8",
                "X-Invora-Signature": signature_header,
                "X-Invora-Event": event_type,
                "X-Invora-Delivery": delivery_key,
                "User-Agent": "Invora-Webhooks/1.0",
            }
            try:
                async with httpx.AsyncClient(
                    timeout=self._timeout,
                    transport=self._transport,
                    follow_redirects=False,  # иначе SSRF-проверка обходится через 302
                ) as client:
                    async with client.stream("POST", url, content=body, headers=headers) as resp:
                        snippet = await self._read_capped(resp)
                        last_status = resp.status_code
                        last_snippet = snippet[:1024]
                        if 200 <= resp.status_code < 300:
                            return DeliveryResult(
                                ok=True,
                                attempts=attempt,
                                status_code=resp.status_code,
                                response_snippet=last_snippet,
                                delivery_id=delivery_key,
                                signature=signature_header,
                            )
                        if not self._is_retryable_status(resp.status_code):
                            return DeliveryResult(
                                ok=False,
                                attempts=attempt,
                                status_code=resp.status_code,
                                error=_error(
                                    "hook.error.rejected",
                                    language_code,
                                    status=resp.status_code,
                                ),
                                response_snippet=last_snippet,
                                delivery_id=delivery_key,
                                signature=signature_header,
                            )
                        last_error = _error(
                            "hook.error.status",
                            language_code,
                            status=resp.status_code,
                        )
            except httpx.HTTPError as exc:
                last_error = _error(
                    "hook.error.network",
                    language_code,
                    kind=type(exc).__name__,
                    reason=exc,
                )

        return DeliveryResult(
            ok=False,
            attempts=self._max_attempts,
            status_code=last_status,
            error=last_error or _error("hook.error.attempts", language_code),
            response_snippet=last_snippet,
            delivery_id=delivery_key,
            signature=signature_header,
            # Попытки кончились на 5xx или сетевой ошибке — получатель жив,
            # но не справляется. Такой случай имеет смысл повторить позже.
            retryable=True,
        )
