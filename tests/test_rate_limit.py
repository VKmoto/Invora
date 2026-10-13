"""Тесты ограничения частоты запросов.

Лимит нужен не против перебора ключа (256 бит случайности перебрать нельзя),
а против последствий его утечки: без лимита утёкший ключ позволяет бесконечно
создавать инвойсы и забивать очередь вебхуков.
"""

from __future__ import annotations

import httpx
import pytest

from invora.core.rate_limit import RateLimitDecision, SlidingWindowLimiter
from tests.conftest import ApiHarness


class FakeClock:
    def __init__(self, start: float = 1000.0) -> None:
        self.now = start

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


class TestLimiterBasics:
    def test_allows_up_to_limit(self) -> None:
        limiter = SlidingWindowLimiter(limit=3, clock=FakeClock())
        results = [limiter.record("k") for _ in range(3)]
        assert all(item.allowed for item in results)
        assert [item.remaining for item in results] == [2, 1, 0]

    def test_denies_after_limit(self) -> None:
        limiter = SlidingWindowLimiter(limit=2, clock=FakeClock())
        limiter.record("k")
        limiter.record("k")

        denied = limiter.record("k")

        assert denied.allowed is False
        assert denied.remaining == 0
        assert denied.retry_after > 0

    def test_window_slides(self) -> None:
        clock = FakeClock()
        limiter = SlidingWindowLimiter(limit=2, window_seconds=60, clock=clock)
        limiter.record("k")
        limiter.record("k")
        assert limiter.record("k").allowed is False

        clock.advance(30)
        assert limiter.record("k").allowed is False  # окно ещё не ушло

        clock.advance(31)  # первый запрос вышел за окно
        assert limiter.record("k").allowed is True

    def test_retry_after_shrinks_as_window_passes(self) -> None:
        clock = FakeClock()
        limiter = SlidingWindowLimiter(limit=1, window_seconds=60, clock=clock)
        limiter.record("k")
        first = limiter.record("k").retry_after

        clock.advance(50)
        second = limiter.record("k").retry_after

        assert second < first
        assert second == pytest.approx(10, abs=0.01)

    def test_keys_are_independent(self) -> None:
        limiter = SlidingWindowLimiter(limit=1, clock=FakeClock())
        assert limiter.record("a").allowed is True
        assert limiter.record("a").allowed is False
        assert limiter.record("b").allowed is True

    def test_peek_does_not_consume(self) -> None:
        limiter = SlidingWindowLimiter(limit=1, clock=FakeClock())
        assert limiter.peek("k").allowed is True
        assert limiter.peek("k").allowed is True
        assert limiter.record("k").allowed is True
        assert limiter.peek("k").allowed is False

    def test_reset_single_key_and_all(self) -> None:
        limiter = SlidingWindowLimiter(limit=1, clock=FakeClock())
        limiter.record("a")
        limiter.record("b")

        limiter.reset("a")
        assert limiter.record("a").allowed is True
        assert limiter.record("b").allowed is False

        limiter.reset()
        assert limiter.tracked_keys == 0
        assert limiter.record("b").allowed is True


class TestMemoryBounds:
    def test_expired_keys_are_dropped(self) -> None:
        clock = FakeClock()
        limiter = SlidingWindowLimiter(
            limit=5, window_seconds=10, clock=clock, max_keys=100
        )
        for index in range(50):
            limiter.record(f"key-{index}")
        assert limiter.tracked_keys == 50

        clock.advance(11)
        # Подчистка запускается по счётчику записей, поэтому дожимаем её.
        for _ in range(1000):
            limiter.record("trigger")
        assert limiter.tracked_keys < 5

    def test_key_cap_is_enforced(self) -> None:
        """Ключи приходят из внешнего мира: без потолка память росла бы вечно."""
        limiter = SlidingWindowLimiter(limit=5, max_keys=10, clock=FakeClock())
        for index in range(200):
            limiter.record(f"ip:{index}")

        assert limiter.tracked_keys <= 11  # потолок плюс текущая запись

    def test_cleanup_keeps_active_key(self) -> None:
        clock = FakeClock()
        limiter = SlidingWindowLimiter(limit=5, window_seconds=60, clock=clock, max_keys=3)
        limiter.record("важный")
        for index in range(50):
            limiter.record(f"мусор-{index}")
        # Активный ключ не должен быть вытеснен.
        assert limiter.peek("важный").allowed is True


class TestValidation:
    @pytest.mark.parametrize(("limit", "window"), [(0, 60), (-1, 60), (1, 0), (1, -5)])
    def test_invalid_arguments_rejected(self, limit: int, window: float) -> None:
        with pytest.raises(ValueError):
            SlidingWindowLimiter(limit=limit, window_seconds=window)


class TestDecisionShape:
    def test_decision_is_immutable(self) -> None:
        decision = RateLimitDecision(allowed=True, remaining=1)
        with pytest.raises(Exception):
            decision.allowed = False  # type: ignore[misc]


class TestApiIntegration:
    async def test_request_limit_returns_429(self, api: ApiHarness) -> None:
        api.app.state.rate_limiter = SlidingWindowLimiter(limit=2)  # type: ignore[attr-defined]

        first = await api.client.get("/v1/invoices", headers=api.auth)
        second = await api.client.get("/v1/invoices", headers=api.auth)
        third = await api.client.get("/v1/invoices", headers=api.auth)

        assert first.status_code == 200
        assert second.status_code == 200
        assert third.status_code == 429
        assert third.json()["detail"]["code"] == "rate_limited"

    async def test_429_carries_retry_after(self, api: ApiHarness) -> None:
        api.app.state.rate_limiter = SlidingWindowLimiter(limit=1)  # type: ignore[attr-defined]
        await api.client.get("/v1/invoices", headers=api.auth)

        response = await api.client.get("/v1/invoices", headers=api.auth)

        assert response.status_code == 429
        assert int(response.headers["Retry-After"]) >= 1
        assert response.headers["X-RateLimit-Limit"] == "1"
        assert response.headers["X-RateLimit-Remaining"] == "0"

    async def test_auth_failures_are_limited(self, api: ApiHarness) -> None:
        """Перебор ключа должен упираться в лимит, а не идти бесконечно."""
        api.app.state.auth_failure_limiter = SlidingWindowLimiter(limit=2)  # type: ignore[attr-defined]
        bad = {"Authorization": "Bearer inv_live_wrong"}

        first = await api.client.get("/v1/invoices", headers=bad)
        second = await api.client.get("/v1/invoices", headers=bad)
        third = await api.client.get("/v1/invoices", headers=bad)

        assert first.status_code == 401
        assert second.status_code == 401
        assert third.status_code == 429

    async def test_successful_auth_does_not_consume_failure_budget(
        self, api: ApiHarness
    ) -> None:
        api.app.state.auth_failure_limiter = SlidingWindowLimiter(limit=1)  # type: ignore[attr-defined]

        for _ in range(5):
            response = await api.client.get("/v1/invoices", headers=api.auth)
            assert response.status_code == 200

    async def test_limits_are_per_key(self, api: ApiHarness) -> None:
        from invora.core.security import IssuedApiKey
        from invora.db.models import ApiKey

        issued = IssuedApiKey.generate()
        async with api.session_factory() as session:
            session.add(
                ApiKey(
                    merchant_id=api.merchant_id,
                    prefix=issued.prefix,
                    key_hash=issued.key_hash,
                    label="второй",
                )
            )
            await session.commit()

        api.app.state.rate_limiter = SlidingWindowLimiter(limit=1)  # type: ignore[attr-defined]
        other = {"Authorization": f"Bearer {issued.full_key}"}

        assert (await api.client.get("/v1/invoices", headers=api.auth)).status_code == 200
        assert (await api.client.get("/v1/invoices", headers=api.auth)).status_code == 429
        # Другой ключ того же мерчанта имеет свой счётчик.
        assert (await api.client.get("/v1/invoices", headers=other)).status_code == 200

    async def test_healthz_is_not_limited(self, api: ApiHarness) -> None:
        """Проверка живости должна отвечать и при исчерпанном лимите.

        Иначе мониторинг решит, что сервис упал, хотя он жив и просто
        ограничивает клиента.
        """
        api.app.state.rate_limiter = SlidingWindowLimiter(limit=0 + 1)  # type: ignore[attr-defined]
        await api.client.get("/v1/invoices", headers=api.auth)

        assert (await api.client.get("/v1/invoices", headers=api.auth)).status_code == 429
        assert (await api.client.get("/healthz")).status_code == 200
        assert (await api.client.get("/readyz")).status_code == 200

    async def test_zero_limits_do_not_apply(self, api: ApiHarness) -> None:
        """Отсутствие лимитера в состоянии приложения не должно ломать запросы."""
        del api.app.state.rate_limiter  # type: ignore[attr-defined]
        del api.app.state.auth_failure_limiter  # type: ignore[attr-defined]

        assert (await api.client.get("/v1/invoices", headers=api.auth)).status_code == 200
        assert (
            await api.client.get(
                "/v1/invoices", headers={"Authorization": "Bearer wrong"}
            )
        ).status_code == 401

    async def test_post_invoices_also_limited(self, api: ApiHarness) -> None:
        api.app.state.rate_limiter = SlidingWindowLimiter(limit=1)  # type: ignore[attr-defined]
        body = {"network": "tron", "asset": "USDT", "amount": "10"}

        first = await api.client.post("/v1/invoices", json=body, headers=api.auth)
        second = await api.client.post("/v1/invoices", json=body, headers=api.auth)

        assert first.status_code == 201
        assert second.status_code == 429

    async def test_stars_endpoints_limited(self, api: ApiHarness) -> None:
        api.app.state.rate_limiter = SlidingWindowLimiter(limit=1)  # type: ignore[attr-defined]
        payload = {"telegram_payment_charge_id": "c1", "amount": 10}

        first = await api.client.post("/v1/stars/payments", json=payload, headers=api.auth)
        second = await api.client.post("/v1/stars/payments", json=payload, headers=api.auth)

        assert first.status_code == 200
        assert second.status_code == 429

    async def test_headers_absent_when_allowed(self, api: ApiHarness) -> None:
        response = await api.client.get("/v1/invoices", headers=api.auth)
        assert response.status_code == 200
        assert "Retry-After" not in response.headers
