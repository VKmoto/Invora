"""Ограничение частоты запросов.

Зачем: API-ключ — 256 бит случайности, перебрать его нельзя. Но без лимита
можно бесконечно долбить эндпоинт создания инвойсов чужого мерчанта (если ключ
утёк), забивать очередь вебхуков и выжигать квоту RPC. Лимит превращает
утечку ключа из «немедленно и безгранично» в «заметно и ограниченно».

Реализация — скользящее окно в памяти процесса. Это осознанное упрощение:
на Amvera все роли живут в одном процессе, поэтому счётчики общие. При
горизонтальном масштабировании лимит придётся вынести в общее хранилище
(PostgreSQL или Redis), иначе он умножится на число процессов. Это записано
и в `docs/ARCHITECTURE.md`.

Скользящее окно выбрано вместо фиксированного: фиксированное позволяет
отправить двойную норму на стыке окон (все 120 в конце минуты и ещё 120
в начале следующей).
"""

from __future__ import annotations

import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass

#: Сколько ключей держим в памяти. Защита от роста при разборе, когда ключи
#: приходят из внешнего мира (например, IP-адреса).
DEFAULT_MAX_KEYS = 10_000
#: Как часто подчищать истёкшие ключи, в записях.
CLEANUP_EVERY = 1_000


@dataclass(frozen=True, slots=True)
class RateLimitDecision:
    allowed: bool
    #: Сколько запросов осталось в текущем окне.
    remaining: int
    #: Через сколько секунд имеет смысл повторить. Ноль, если можно сейчас.
    retry_after: float = 0.0


class SlidingWindowLimiter:
    def __init__(
        self,
        *,
        limit: int,
        window_seconds: float = 60.0,
        clock: Callable[[], float] = time.monotonic,
        max_keys: int = DEFAULT_MAX_KEYS,
    ) -> None:
        if limit < 1:
            raise ValueError(f"лимит должен быть положительным: {limit}")
        if window_seconds <= 0:
            raise ValueError(f"окно должно быть положительным: {window_seconds}")
        self._limit = limit
        self._window = window_seconds
        self._clock = clock
        self._max_keys = max(1, max_keys)
        self._hits: dict[str, deque[float]] = {}
        #: Счётчик вызовов, а не разрешённых запросов. Если считать только
        #: разрешённые, ключ, упёршийся в лимит, остановит счётчик — и уборка
        #: истёкших ключей не запустится уже никогда.
        self._calls = 0

    @property
    def limit(self) -> int:
        return self._limit

    @property
    def tracked_keys(self) -> int:
        return len(self._hits)

    def _bucket(self, key: str, now: float) -> deque[float]:
        bucket = self._hits.get(key)
        if bucket is None:
            bucket = deque()
            self._hits[key] = bucket
        cutoff = now - self._window
        while bucket and bucket[0] <= cutoff:
            bucket.popleft()
        return bucket

    def _denied(self, bucket: deque[float], now: float) -> RateLimitDecision:
        oldest = bucket[0]
        return RateLimitDecision(
            allowed=False,
            remaining=0,
            retry_after=max(0.0, self._window - (now - oldest)),
        )

    def peek(self, key: str) -> RateLimitDecision:
        """Посмотреть, не исчерпан ли лимит, ничего не записывая."""
        now = self._clock()
        bucket = self._bucket(key, now)
        if len(bucket) >= self._limit:
            return self._denied(bucket, now)
        return RateLimitDecision(allowed=True, remaining=self._limit - len(bucket))

    def record(self, key: str) -> RateLimitDecision:
        """Записать запрос и вернуть решение по нему."""
        self._calls += 1
        now = self._clock()
        bucket = self._bucket(key, now)
        if len(bucket) >= self._limit:
            self._maybe_cleanup(now)
            return self._denied(bucket, now)
        bucket.append(now)
        self._maybe_cleanup(now)
        return RateLimitDecision(allowed=True, remaining=self._limit - len(bucket))

    def reset(self, key: str | None = None) -> None:
        if key is None:
            self._hits.clear()
            self._calls = 0
            return
        self._hits.pop(key, None)

    def _drop_expired(self, now: float) -> None:
        cutoff = now - self._window
        for key in list(self._hits):
            bucket = self._hits[key]
            while bucket and bucket[0] <= cutoff:
                bucket.popleft()
            if not bucket:
                del self._hits[key]

    def _maybe_cleanup(self, now: float) -> None:
        over_capacity = len(self._hits) > self._max_keys
        if not over_capacity and self._calls % CLEANUP_EVERY:
            return
        self._drop_expired(now)
        if len(self._hits) <= self._max_keys:
            return
        # Всё ещё больше предела: выкидываем ключи с самой старой активностью.
        # Случай редкий, поэтому сортировка допустима.
        ordered = sorted(
            self._hits.items(), key=lambda item: item[1][-1] if item[1] else 0.0
        )
        for key, _bucket in ordered[: len(self._hits) - self._max_keys]:
            self._hits.pop(key, None)
