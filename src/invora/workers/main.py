"""Точка входа фоновых воркеров Invora.

Четыре независимых цикла в одном процессе:
  * matcher   — читает новые блоки Tron и сопоставляет переводы с инвойсами;
  * confirmer — считает подтверждения, закрывает инвойсы и ловит реорги;
  * delivery  — разбирает очередь вебхуков;
  * reaper    — закрывает просроченные инвойсы, освобождая уникальные суммы.

Падение на одном проходе не останавливает воркер: иначе одна сетевая ошибка
прекратила бы обработку платежей до ручного перезапуска. Ошибка логируется,
следующий проход идёт по расписанию.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable

from invora.chains.tron import TronClient
from invora.core.config import Settings, get_settings
from invora.core.security import SecretBox
from invora.db.session import build_engine, build_session_factory
from invora.webhooks.dispatcher import WebhookDispatcher
from invora.workers.confirmer import Confirmer
from invora.workers.delivery import WebhookDeliveryWorker
from invora.workers.matcher import TronMatcher
from invora.workers.reaper import InvoiceReaper

logger = logging.getLogger(__name__)

Action = Callable[[], Awaitable[object]]


async def run_loop(name: str, interval: float, action: Action, stop: asyncio.Event) -> None:
    """Цикл одного воркера с фиксированным интервалом между проходами."""
    logger.info("воркер %s запущен, интервал %.0f с", name, interval)
    while not stop.is_set():
        started = time.monotonic()
        try:
            result = await action()
            # На INFO это был бы спам каждые 15 секунд; значимые события
            # воркеры логируют сами.
            logger.debug("воркер %s: %s", name, result)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("воркер %s упал на проходе", name)
        delay = max(0.0, interval - (time.monotonic() - started))
        try:
            await asyncio.wait_for(stop.wait(), timeout=delay)
        except asyncio.TimeoutError:
            pass
    logger.info("воркер %s остановлен", name)


def build_plan(settings: Settings, session_factory) -> list[tuple[str, float, Action]]:
    """Собрать список воркеров под текущую конфигурацию."""
    client = TronClient(
        settings.tron_rpc_urls,
        api_key=settings.trongrid_api_key,
        timeout=settings.webhook_timeout_seconds * 3,
    )
    matcher = TronMatcher(
        session_factory=session_factory,
        client=client,
        safe_lag=settings.tron_safe_lag,
        start_lag=settings.tron_safe_lag,
        max_blocks_per_pass=settings.tron_max_blocks_per_pass,
    )
    confirmer = Confirmer(
        session_factory=session_factory,
        client=client,
        reorg_window=settings.reorg_window_blocks,
    )
    reaper = InvoiceReaper(
        session_factory=session_factory,
        partial_grace_seconds=settings.partial_grace_seconds,
    )

    plan: list[tuple[str, float, Action]] = [
        ("matcher", settings.matcher_interval_seconds, matcher.scan_once),
        ("confirmer", settings.confirmer_interval_seconds, confirmer.run_once),
        ("reaper", settings.reaper_interval_seconds, reaper.run_once),
    ]

    if settings.secret_key:
        dispatcher = WebhookDispatcher(
            timeout=settings.webhook_timeout_seconds,
            # Повторы планирует воркер очереди, а не диспетчер: спать внутри
            # HTTP-вызова, удерживая аренду строки, нельзя.
            max_attempts=1,
            max_response_bytes=settings.webhook_response_max_bytes,
        )
        delivery = WebhookDeliveryWorker(
            session_factory=session_factory,
            dispatcher=dispatcher,
            secret_box=SecretBox(settings.secret_key),
            max_attempts=settings.webhook_max_attempts,
        )
        plan.append(("delivery", settings.delivery_interval_seconds, delivery.run_once))
    else:
        logger.warning(
            "INVORA_SECRET_KEY не задан: доставка вебхуков отключена, "
            "события будут копиться в очереди"
        )
    return plan


def _install_signal_handlers(stop: asyncio.Event) -> None:
    """Аккуратное завершение по SIGTERM — на Linux (Amvera) это штатный рестарт."""
    import signal

    loop = asyncio.get_running_loop()
    for signal_name in ("SIGTERM", "SIGINT"):
        signal_number = getattr(signal, signal_name, None)
        if signal_number is None:
            continue
        try:
            loop.add_signal_handler(signal_number, stop.set)
        except NotImplementedError:
            # Windows: ProactorEventLoop не умеет add_signal_handler.
            # Там завершение приходит через KeyboardInterrupt.
            return


async def run(settings: Settings) -> None:
    engine = build_engine(settings.database_url)
    session_factory = build_session_factory(engine)
    stop = asyncio.Event()
    _install_signal_handlers(stop)

    plan = build_plan(settings, session_factory)
    logger.info("воркеров в плане: %s (%s)", len(plan), ", ".join(name for name, _, _ in plan))

    tasks = [
        asyncio.create_task(run_loop(name, interval, action, stop), name=name)
        for name, interval, action in plan
    ]
    try:
        await asyncio.gather(*tasks)
    except asyncio.CancelledError:
        pass
    finally:
        stop.set()
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        await engine.dispose()
        logger.info("воркеры остановлены")


def main() -> None:
    settings = get_settings()
    logging.basicConfig(
        level=getattr(logging, settings.log_level.upper(), logging.INFO),
        format="%(asctime)s %(levelname)-7s %(name)s: %(message)s",
    )
    try:
        asyncio.run(run(settings))
    except KeyboardInterrupt:
        logger.info("остановка по Ctrl+C")


if __name__ == "__main__":
    main()
