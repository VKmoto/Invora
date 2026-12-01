"""Точка входа фоновых воркеров Invora.

На каждую включённую сеть запускаются свои матчер и конфирмер, плюс общие
уборщик и доставка вебхуков. Сети независимы: падение чтения BSC не должно
останавливать обработку Tron.

Падение на одном проходе не останавливает воркер: иначе одна сетевая ошибка
прекратила бы обработку платежей до ручного перезапуска. Ошибка логируется,
следующий проход идёт по расписанию.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from invora.chains.base import ChainAdapter
from invora.chains.evm import EvmClient
from invora.chains.solana import SolanaClient
from invora.chains.ton import TonClient
from invora.chains.tron import TronClient
from invora.core.assets import assets_for_network
from invora.core.config import Settings, get_settings
from invora.core.heartbeat import beat_forever
from invora.core.preflight import Level, collect_issues, errors
from invora.core.security import SecretBox
from invora.db.models import Wallet
from invora.db.session import (
    build_engine,
    build_session_factory,
    describe_db_error,
    is_connection_error,
)
from invora.webhooks.dispatcher import WebhookDispatcher
from invora.workers.confirmer import Confirmer
from invora.workers.delivery import WebhookDeliveryWorker
from invora.workers.matcher import ChainMatcher
from invora.workers.notifier import TelegramNotifier
from invora.workers.reaper import InvoiceReaper

logger = logging.getLogger(__name__)

Action = Callable[[], Awaitable[object]]


#: Пауза между проходами, пока воркер догоняет вершину цепи.
#:
#: Не ноль: без паузы воркер молотит провайдера запросами и хуже слышит
#: остановку. Секунды достаточно, чтобы не устраивать штурм и при этом
#: не терять время на ровном месте.
CATCH_UP_PAUSE_SECONDS = 1.0


async def run_loop(name: str, interval: float, action: Action, stop: asyncio.Event) -> None:
    """Цикл одного воркера с фиксированным интервалом между проходами."""
    logger.info("воркер %s запущен, интервал %.0f с", name, interval)
    while not stop.is_set():
        started = time.monotonic()
        result: object | None = None
        try:
            result = await action()
            # На INFO это был бы спам каждые 15 секунд; значимые события
            # воркеры логируют сами.
            logger.debug("воркер %s: %s", name, result)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            # Недоступная база — это авария инфраструктуры, а не падение
            # воркера: проход пропущен, следующий придёт по расписанию.
            # Раньше на это писалось ERROR «воркер упал» с полным стеком,
            # и живая авария базы Amvera выглядела как ошибка приложения.
            if is_connection_error(exc):
                logger.warning(
                    "воркер %s: база недоступна, проход пропущен (%s)",
                    name,
                    describe_db_error(exc),
                )
            else:
                logger.exception("воркер %s упал на проходе", name)
        delay = max(0.0, interval - (time.monotonic() - started))
        # Догон. Фиксированная пауза рассчитана на ровную работу: когда воркер
        # не отстаёт, она безвредна. Но пока разрыв с вершиной большой, пауза
        # только удлиняет отставание — а платёж, лежащий в непрочитанных
        # блоках, не найден. Признак берётся у результата: цикл обслуживает
        # разные воркеры, и об отставании знает только тот, кто читает цепь.
        if getattr(result, "catch_up", False):
            delay = min(delay, CATCH_UP_PAUSE_SECONDS)
        try:
            await asyncio.wait_for(stop.wait(), timeout=delay)
        except asyncio.TimeoutError:
            pass
    logger.info("воркер %s остановлен", name)


def build_adapters(settings: Settings) -> list[ChainAdapter]:
    """Создать адаптеры сетей, включённых в конфигурации.

    Сеть без RPC-адресов просто не создаётся — так BSC остаётся выключенной,
    пока Tron не проверен живым платежом.
    """
    timeout = settings.webhook_timeout_seconds * 3
    adapters: list[ChainAdapter] = []

    if settings.tron_rpc_urls:
        adapters.append(
            TronClient(
                settings.tron_rpc_urls,
                api_key=settings.trongrid_api_key,
                timeout=timeout,
                concurrency=settings.tron_concurrency,
                scan_mode=settings.tron_scan_mode,
                block_rpc_urls=settings.tron_block_rpc_urls,
                max_v1_pages=settings.tron_max_v1_pages,
                address_overlap_blocks=settings.tron_address_overlap_blocks,
            )
        )

    if settings.bsc_rpc_urls:
        contracts = {
            asset.contract for asset in assets_for_network("bsc") if asset.contract
        }
        if not contracts:
            logger.error(
                "BSC включена, но в реестре нет верифицированного актива — сеть пропущена"
            )
        else:
            adapters.append(
                EvmClient(
                    settings.bsc_rpc_urls,
                    network="bsc",
                    contracts=contracts,
                    timeout=timeout,
                )
            )

    if settings.ton_api_url:
        contracts = {
            asset.contract for asset in assets_for_network("ton") if asset.contract
        }
        if not contracts:
            logger.error(
                "TON включён, но в реестре нет верифицированного актива — сеть пропущена"
            )
        else:
            adapters.append(
                TonClient(
                    settings.ton_api_url,
                    api_key=settings.ton_api_key or None,
                    jetton_masters=contracts,
                    timeout=timeout,
                    overlap_seconds=settings.ton_overlap_seconds,
                )
            )

    if settings.solana_rpc_urls:
        mints = {
            asset.contract for asset in assets_for_network("solana") if asset.contract
        }
        if not mints:
            logger.error(
                "Solana включена, но в реестре нет верифицированного актива — сеть пропущена"
            )
        else:
            adapters.append(
                SolanaClient(
                    settings.solana_rpc_urls,
                    mints=mints,
                    timeout=timeout,
                    overlap_slots=settings.solana_overlap_slots,
                )
            )

    if not adapters:
        logger.error("не включено ни одной сети: проверьте INVORA_TRON_RPC_URLS")
    return adapters


#: Длительность блока (слота) в секундах: по ней порог отставания переводится
#: из «блоков» в одно и то же ВРЕМЯ для всех сетей. Solana меряется слотами
#: и растёт в 7.5 раза быстрее блока BSC, поэтому её порог в единицах сети
#: должен быть во столько же раз больше.
CHAIN_BLOCK_SECONDS = {"tron": 3.0, "bsc": 3.0, "ton": 5.0, "solana": 0.4}

#: Длительность блока, к которой привязано число в настройке.
REFERENCE_BLOCK_SECONDS = 3.0


def cheap_blocks_for(settings: Settings, network: str) -> int | None:
    """Потолок чтения для сети, которая умеет читать дёшево.

    Дёшево — значит «один запрос на адрес за интервал времени», а не запрос
    на каждый блок: так читает Tron через TronGrid v1 (`/v1/accounts/…`).
    В этом режиме диапазон за проход можно брать во много раз шире, потому что
    число запросов от него почти не зависит. Нужно это для догона: после
    перезапуска разрыв измеряется тысячами блоков, а обычный потолок в 50
    блоков закрывал бы его десятками минут.

    Если адаптер по какой-то причине перешёл на чтение блоками (узел без v1),
    потолок снова становится обычным — это решает `matcher._batch_size`.
    """
    if network == "tron":
        return settings.tron_address_blocks_per_pass
    return None


def lag_warn_blocks_for(settings: Settings, network: str) -> int:
    """Порог отставания для сети — в ЕЁ единицах измерения.

    ЗАЧЕМ ПЕРЕСЧЁТ. Порог задан одним числом (`INVORA_MATCHER_LAG_WARN_BLOCKS`),
    а блоки у сетей разной длительности. Одно и то же «200» означало разное
    время: у BSC это 10 минут, у Solana — 80 СЕКУНД. Solana из-за этого
    предупреждала почти каждый проход, а тревога владельцу приходила на
    отставании в 13 минут против 100 минут у BSC — то есть сигнал был
    несопоставим между сетями, и это увидел владелец в логах Amvera.

    Число в настройке означает «блоков сети с блоками по 3 секунды» (BSC, Tron),
    а для остальных пересчитывается по длительности их блока (слота). Так один
    и тот же порог означает одно и то же ВРЕМЯ отставания во всех сетях.
    """
    block_seconds = CHAIN_BLOCK_SECONDS.get(network, REFERENCE_BLOCK_SECONDS)
    factor = REFERENCE_BLOCK_SECONDS / block_seconds
    return max(1, round(settings.matcher_lag_warn_blocks * factor))


def _scan_params(settings: Settings, network: str) -> tuple[int, int]:
    """(безопасный отступ от вершины, потолок за проход).

    Единицы измерения у сетей разные, и путать их нельзя. У Tron и EVM это
    блоки, у TON — СЕКУНДЫ времени мастерчейн-блока, у Solana — СЛОТЫ.
    Перепутать легко, а последствие тяжёлое: «отступ 30» для Tron означает
    30 блоков, для TON — 30 секунд, для Solana — 30 слотов (около 12 секунд).
    """
    if network == "tron":
        return settings.tron_safe_lag, settings.tron_max_blocks_per_pass
    if network == "ton":
        return settings.ton_safe_lag, settings.ton_max_seconds_per_pass
    if network == "solana":
        return settings.solana_safe_lag, settings.solana_max_slots_per_pass
    return settings.evm_safe_lag, settings.evm_max_blocks_per_pass


def build_plan(settings: Settings, session_factory) -> list[tuple[str, float, Action]]:
    """Собрать список воркеров под текущую конфигурацию."""
    plan: list[tuple[str, float, Action]] = []

    for adapter in build_adapters(settings):
        network = adapter.network
        safe_lag, max_blocks = _scan_params(settings, network)

        matcher = ChainMatcher(
            session_factory=session_factory,
            client=adapter,
            network=network,
            safe_lag=safe_lag,
            start_lag=safe_lag,
            max_blocks_per_pass=max_blocks,
            cheap_blocks_per_pass=cheap_blocks_for(settings, network),
            lag_warn_blocks=lag_warn_blocks_for(settings, network),
            catch_up_blocks=settings.matcher_catch_up_blocks,
            max_lookback_blocks=settings.matcher_max_lookback_blocks,
        )
        confirmer = Confirmer(
            session_factory=session_factory,
            client=adapter,
            network=network,
            reorg_window=settings.reorg_window_blocks,
        )
        plan.append(
            (f"matcher:{network}", settings.matcher_interval_seconds, matcher.scan_once)
        )
        plan.append(
            (f"confirmer:{network}", settings.confirmer_interval_seconds, confirmer.run_once)
        )

    reaper = InvoiceReaper(
        session_factory=session_factory,
        partial_grace_seconds=settings.partial_grace_seconds,
    )
    plan.append(("reaper", settings.reaper_interval_seconds, reaper.run_once))

    if settings.secret_key:
        dispatcher = WebhookDispatcher(
            timeout=settings.webhook_timeout_seconds,
            # Повторы планирует воркер очереди, а не диспетчер: спать внутри
            # HTTP-вызова, удерживая аренду строки, нельзя.
            max_attempts=1,
            max_response_bytes=settings.webhook_response_max_bytes,
            # Режим разработки. В проде запрещён и не даст запуститься.
            allow_local_targets=settings.webhook_allow_local_targets,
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

    if settings.telegram_bot_token:
        notifier = TelegramNotifier(
            session_factory=session_factory,
            token=settings.telegram_bot_token,
            api_base=settings.telegram_api_base,
            proxy=settings.telegram_proxy.strip() or None,
            max_attempts=settings.notification_max_attempts,
            timeout=settings.webhook_timeout_seconds * 2,
        )
        plan.append(
            ("notifier", settings.notification_interval_seconds, notifier.run_once)
        )
    else:
        logger.warning(
            "INVORA_TELEGRAM_BOT_TOKEN не задан: сообщения мерчантам "
            "отправляться не будут, они останутся в очереди"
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


async def warn_about_unread_networks(
    session_factory: async_sessionmaker[AsyncSession],
    adapter_networks: set[str],
) -> list[str]:
    """Сети, в которых есть активные кошельки, но нет ни одного читателя.

    Такой кошелёк — это готовый отказ, причём худшего вида: продавец его
    добавил, счета выставляются, клиент платит — а сервис молчит, потому что
    сеть не читается. Ни ошибки, ни записи в журнале: тишина.

    Поэтому о расхождении сообщается ГРОМКО и при каждом запуске, а не один
    раз: настройку могли поменять после того, как кошельки уже появились.
    Возвращает список сетей — для проверок и для журнала.
    """
    async with session_factory() as session:
        result = await session.execute(
            select(Wallet.network).where(Wallet.is_active.is_(True)).distinct()
        )
    unread = sorted(set(result.scalars()) - adapter_networks)

    for network in unread:
        logger.error(
            "в сети %s есть активные кошельки, но сеть не читается: платежи "
            "в неё никто не найдёт. Проверьте настройки этой сети — иначе "
            "сервис будет молчать о поступивших деньгах",
            network,
        )
    return unread


async def run(settings: Settings) -> None:
    engine = build_engine(settings.database_url)
    session_factory = build_session_factory(engine)
    stop = asyncio.Event()
    _install_signal_handlers(stop)

    plan = build_plan(settings, session_factory)
    logger.info("воркеров в плане: %s (%s)", len(plan), ", ".join(name for name, _, _ in plan))

    await warn_about_unread_networks(
        session_factory, {adapter.network for adapter in build_adapters(settings)}
    )

    tasks = [
        asyncio.create_task(run_loop(name, interval, action, stop), name=name)
        for name, interval, action in plan
    ]
    # Признак жизни: супервизор перезапускает роль, которая перестала
    # отмечаться. Зависшие воркеры — самый тихий отказ из возможных:
    # приложение живо, счета выставляются, а цепь не читает никто.
    tasks.append(asyncio.create_task(beat_forever(), name="heartbeat"))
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

    issues = collect_issues(settings, needs_telegram=False)
    for issue in issues:
        if issue.level is Level.ERROR:
            logger.error("%s", issue.message)
    for issue in issues:
        if issue.level is Level.WARNING:
            logger.warning("%s", issue.message)
    if errors(issues):
        # Опасное сочетание настроек опаснее отсутствия сервиса: воркер,
        # пишущий суммы 18-значных активов в SQLite, портит данные молча.
        raise SystemExit(2)

    try:
        asyncio.run(run(settings))
    except KeyboardInterrupt:
        logger.info("остановка по Ctrl+C")


if __name__ == "__main__":
    main()
