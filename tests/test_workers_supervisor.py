"""Тесты супервизора воркеров: состав плана и изоляция ошибок.

Изоляция здесь не украшение: если одна сетевая ошибка остановит цикл,
обработка платежей встанет до ручного перезапуска.
"""

from __future__ import annotations

import asyncio

from invora.core.config import Settings
from invora.core.security import SecretBox
from invora.workers.main import (
    _install_signal_handlers,
    build_plan,
    cheap_blocks_for,
    lag_warn_blocks_for,
    run_loop,
)
from invora.workers.matcher import ChainMatcher


class TestCheapReading:
    """Дешёвое чтение (адресное) получает широкий диапазон, дорогое — узкий.

    Проверка появилась после разбора живых логов: Tron в адресном режиме читает
    одним запросом на адрес, поэтому диапазон за проход почти не влияет на
    число запросов — а потолок у него стоял общий, 50 блоков. В обычной жизни
    это незаметно (цепь даёт 10 блоков между проходами), но после перезапуска
    разрыв в тысячи блоков закрывался десятками минут.
    """

    def test_only_tron_reads_cheaply(self) -> None:
        settings = Settings(secret_key="")
        assert cheap_blocks_for(settings, "tron") == 2000
        assert cheap_blocks_for(settings, "bsc") is None
        assert cheap_blocks_for(settings, "solana") is None

    @staticmethod
    def _matcher(mode: str | None, **kwargs) -> ChainMatcher:  # noqa: ANN003
        from types import SimpleNamespace

        client = SimpleNamespace(network="tron")
        if mode is not None:
            client.scan_mode = mode
        return ChainMatcher(
            session_factory=None,  # type: ignore[arg-type] — батч его не трогает
            client=client,  # type: ignore[arg-type]
            max_blocks_per_pass=50,
            cheap_blocks_per_pass=2000,
            **kwargs,
        )

    def test_address_mode_gets_the_wide_range(self) -> None:
        matcher = self._matcher("address")
        assert matcher._batch_size(catch_up=False) == 2000
        assert matcher._batch_size(catch_up=True) == 2000

    def test_block_mode_keeps_the_narrow_range(self) -> None:
        """Узкий узел без v1: 2000 блоков за проход — это часы работы."""
        matcher = self._matcher("block")
        assert matcher._batch_size(catch_up=False) == 50
        assert matcher._batch_size(catch_up=True) == 500

    def test_network_without_modes_is_unaffected(self) -> None:
        """У сетей без режимов чтения обычный потолок и догон."""
        matcher = self._matcher(None)
        assert matcher._batch_size(catch_up=False) == 50
        assert matcher._batch_size(catch_up=True) == 500


class TestLagThreshold:
    """Порог отставания означает одно и то же ВРЕМЯ во всех сетях.

    Проверка появилась после живых логов: одно число «200» означало у BSC
    10 минут, а у Solana — 80 секунд, поэтому Solana предупреждала почти
    каждый проход, а тревога владельцу приходила на 13 минутах отставания
    вместо 100. Сигнал был несопоставим между сетями.
    """

    def test_reference_networks_keep_the_number(self) -> None:
        settings = Settings(secret_key="")
        assert lag_warn_blocks_for(settings, "bsc") == 200
        assert lag_warn_blocks_for(settings, "tron") == 200

    def test_fast_chain_gets_a_bigger_threshold(self) -> None:
        """Слот Solana короче блока BSC в 7.5 раза — порог во столько же больше."""
        settings = Settings(secret_key="")
        assert lag_warn_blocks_for(settings, "solana") == 1500
        assert lag_warn_blocks_for(settings, "ton") == 120

    def test_threshold_means_the_same_time(self) -> None:
        """Главное свойство: порог — это одно и то же время отставания."""
        settings = Settings(secret_key="")
        seconds = {
            "bsc": 3.0,
            "tron": 3.0,
            "ton": 5.0,
            "solana": 0.4,
        }
        minutes = {
            network: lag_warn_blocks_for(settings, network) * block / 60
            for network, block in seconds.items()
        }
        assert max(minutes.values()) - min(minutes.values()) < 1.5, minutes

    def test_unknown_network_falls_back_to_the_reference(self) -> None:
        settings = Settings(secret_key="")
        assert lag_warn_blocks_for(settings, "что-то-новое") == 200


class TestBuildPlan:
    def test_delivery_disabled_without_secret_key(self) -> None:
        plan = build_plan(Settings(secret_key=""), session_factory=None)
        names = [name for name, _, _ in plan]
        assert names == ["matcher:tron", "confirmer:tron", "reaper"]

    def test_delivery_enabled_with_secret_key(self) -> None:
        plan = build_plan(
            Settings(secret_key=SecretBox.generate_key()), session_factory=None
        )
        names = [name for name, _, _ in plan]
        assert "delivery" in names
        assert names[:3] == ["matcher:tron", "confirmer:tron", "reaper"]

    def test_intervals_are_positive(self) -> None:
        plan = build_plan(
            Settings(secret_key=SecretBox.generate_key()), session_factory=None
        )
        assert all(interval > 0 for _, interval, _ in plan)

    def test_bsc_adds_its_own_workers(self) -> None:
        """Сети независимы: падение чтения BSC не должно останавливать Tron."""
        settings = Settings(secret_key="", bsc_rpc_urls=["https://bsc.test"])
        names = [name for name, _, _ in build_plan(settings, session_factory=None)]
        assert "matcher:bsc" in names
        assert "confirmer:bsc" in names
        assert "matcher:tron" in names

    def test_network_can_be_disabled_by_empty_rpc_list(self) -> None:
        settings = Settings(secret_key="", tron_rpc_urls=[], bsc_rpc_urls=[])
        names = [name for name, _, _ in build_plan(settings, session_factory=None)]
        # Сеть без RPC просто не создаётся: остаётся только уборщик.
        assert names == ["reaper"]

    def test_ton_is_off_until_its_api_url_is_set(self) -> None:
        """TON не должен включаться сам собой.

        Иначе кошелёк TON был бы доступен в интерфейсе, а читать его было бы
        нечем: платежи приходили бы, и сервис молчал бы. Это ровно тот случай,
        от которого мы уходили, держа актив неверифицированным.
        """
        settings = Settings(secret_key="")
        names = [name for name, _, _ in build_plan(settings, session_factory=None)]
        assert "matcher:ton" not in names

    def test_ton_adds_its_own_workers(self) -> None:
        settings = Settings(secret_key="", ton_api_url="https://ton.test/api/v3")
        names = [name for name, _, _ in build_plan(settings, session_factory=None)]
        assert "matcher:ton" in names
        assert "confirmer:ton" in names
        assert "matcher:tron" in names

    def test_ton_is_skipped_without_a_verified_asset(self) -> None:
        """Сеть без верифицированного актива включать нельзя.

        Иначе адрес TON принимался бы, а платежей по нему не существовало бы:
        искать нечего, потому что неизвестно, какой токен считать оплатой.
        """
        import invora.workers.main as workers_main

        settings = Settings(secret_key="", ton_api_url="https://ton.test/api/v3")
        original = workers_main.assets_for_network

        def empty(network: str):
            return [] if network == "ton" else original(network)

        workers_main.assets_for_network = empty  # type: ignore[assignment]
        try:
            names = [name for name, _, _ in build_plan(settings, session_factory=None)]
        finally:
            workers_main.assets_for_network = original  # type: ignore[assignment]
        assert "matcher:ton" not in names

    def test_solana_is_off_until_its_rpc_is_set(self) -> None:
        settings = Settings(secret_key="")
        names = [name for name, _, _ in build_plan(settings, session_factory=None)]
        assert "matcher:solana" not in names

    def test_solana_adds_its_own_workers(self) -> None:
        settings = Settings(
            secret_key="", solana_rpc_urls=["https://solana.test"]
        )
        names = [name for name, _, _ in build_plan(settings, session_factory=None)]
        assert "matcher:solana" in names
        assert "confirmer:solana" in names

    def test_scan_units_differ_per_network(self) -> None:
        """У TON единица измерения — секунды, у Tron и EVM — блоки.

        Перепутать их легко, а последствие тяжёлое: «отступ 30» для Tron
        означает 30 блоков, а для TON — 30 секунд. Если подставить блочные
        значения в TON, курсор уедет на годы вперёд и платежи не найдутся.
        """
        from invora.workers.main import _scan_params

        settings = Settings(
            secret_key="",
            tron_safe_lag=1,
            ton_safe_lag=30,
            solana_safe_lag=2,
            evm_safe_lag=2,
            tron_max_blocks_per_pass=50,
            ton_max_seconds_per_pass=3_600,
            solana_max_slots_per_pass=9_000,
            evm_max_blocks_per_pass=2_000,
        )
        assert _scan_params(settings, "tron") == (1, 50)
        assert _scan_params(settings, "ton") == (30, 3_600)
        assert _scan_params(settings, "solana") == (2, 9_000)
        assert _scan_params(settings, "bsc") == (2, 2_000)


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

    async def test_unavailable_database_is_a_warning_not_a_crash(
        self, caplog
    ) -> None:
        """Недоступная база — авария хостинга, а не падение воркера.

        23.10.2026 база Amvera перестала отвечать, и воркер на каждый проход
        писал ERROR «воркер упал на проходе» с полным стеком. Журнал выглядел
        как ошибка приложения, хотя приложение было здорово, — и это сбивало
        с толку при разборе. Теперь про такой проход пишется WARNING с типом
        ошибки и без стека, а цикл идёт дальше.
        """
        calls: list[int] = []

        async def action() -> str:
            calls.append(1)
            raise ConnectionResetError()

        stop = asyncio.Event()
        with caplog.at_level("WARNING"):
            task = asyncio.create_task(run_loop("reaper", 0.01, action, stop))
            await asyncio.sleep(0.15)
            stop.set()
            await asyncio.wait_for(task, timeout=2)

        assert len(calls) >= 2, "цикл остановился на недоступной базе"
        messages = [record.getMessage() for record in caplog.records]
        assert any("база недоступна" in text for text in messages), messages
        assert all(record.levelname == "WARNING" for record in caplog.records)
        # В тексте — тип ошибки: у сетевых исключений текст пустой.
        assert any("ConnectionResetError" in text for text in messages), messages

    async def test_other_errors_stay_errors(self, caplog) -> None:
        """Настоящая ошибка кода по-прежнему ERROR со стеком."""

        async def action() -> None:
            raise ValueError("сломали запрос")

        stop = asyncio.Event()
        with caplog.at_level("ERROR"):
            task = asyncio.create_task(run_loop("reaper", 0.01, action, stop))
            await asyncio.sleep(0.1)
            stop.set()
            await asyncio.wait_for(task, timeout=2)

        errors = [record for record in caplog.records if record.levelname == "ERROR"]
        assert errors, "ошибка кода потерялась"
        assert any("упал на проходе" in record.getMessage() for record in errors)
        assert any(record.exc_info for record in errors), "стек не записан"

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
