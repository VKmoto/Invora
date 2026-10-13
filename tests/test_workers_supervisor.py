"""Тесты супервизора воркеров: состав плана и изоляция ошибок.

Изоляция здесь не украшение: если одна сетевая ошибка остановит цикл,
обработка платежей встанет до ручного перезапуска.
"""

from __future__ import annotations

import asyncio

from invora.core.config import Settings
from invora.core.security import SecretBox
from invora.workers.main import _install_signal_handlers, build_plan, run_loop


class TestBuildPlan:
    def test_delivery_disabled_without_secret_key(self) -> None:
        plan = build_plan(Settings(secret_key=""), session_factory=None)
        names = [name for name, _, _ in plan]
        assert names == ["matcher", "confirmer", "reaper"]

    def test_delivery_enabled_with_secret_key(self) -> None:
        plan = build_plan(
            Settings(secret_key=SecretBox.generate_key()), session_factory=None
        )
        names = [name for name, _, _ in plan]
        assert "delivery" in names
        assert names[:3] == ["matcher", "confirmer", "reaper"]

    def test_intervals_are_positive(self) -> None:
        plan = build_plan(
            Settings(secret_key=SecretBox.generate_key()), session_factory=None
        )
        assert all(interval > 0 for _, interval, _ in plan)


class TestRunLoop:
    async def test_error_does_not_stop_the_loop(self) -> None:
        calls: list[int] = []

        async def action() -> str:
            calls.append(len(calls))
            if len(calls) == 1:
                raise RuntimeError("сбой сети")
            return "ok"

        stop = asyncio.Event()
        task = asyncio.create_task(run_loop("тест", 0.01, action, stop))
        await asyncio.sleep(0.15)
        stop.set()
        await asyncio.wait_for(task, timeout=2)

        # Цикл обязан пережить первый сбой и продолжить работу.
        assert len(calls) >= 2

    async def test_stop_event_prevents_any_call(self) -> None:
        calls: list[int] = []

        async def action() -> None:
            calls.append(1)

        stop = asyncio.Event()
        stop.set()
        await asyncio.wait_for(run_loop("тест", 0.01, action, stop), timeout=2)

        assert calls == []

    async def test_loop_stops_promptly_on_event(self) -> None:
        async def action() -> None:
            return None

        stop = asyncio.Event()
        task = asyncio.create_task(run_loop("тест", 30.0, action, stop))
        await asyncio.sleep(0.05)
        stop.set()
        # Ожидание остановки не должно упираться в интервал в 30 секунд.
        await asyncio.wait_for(task, timeout=2)


class TestSignalHandlers:
    async def test_do_not_raise_on_windows(self) -> None:
        stop = asyncio.Event()
        _install_signal_handlers(stop)  # на Windows просто возвращается
        assert stop.is_set() is False
