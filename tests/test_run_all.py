"""Тесты супервизора трёх ролей.

Проверяется то, от чего зависит доступность сервиса на хостинге: набор команд,
перезапуск упавшего процесса и корректная остановка. Настоящие процессы
не запускаются — подменяются заглушками.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from invora.core.config import Settings
from invora.core.heartbeat import HEARTBEAT_ENV
from invora.core.security import SecretBox
from scripts.run_all import PROJECT_ROOT, Role, Supervisor, build_roles


class FakeProcess:
    def __init__(self, exit_code: int | None = None) -> None:
        self.exit_code = exit_code
        self.terminated = False
        self.killed = False

    def poll(self) -> int | None:
        return self.exit_code

    def terminate(self) -> None:
        self.terminated = True
        self.exit_code = 0

    def wait(self, timeout: float | None = None) -> int | None:
        return self.exit_code

    def kill(self) -> None:
        self.killed = True
        self.exit_code = -9


class TestBuildRoles:
    def test_all_three_roles(self) -> None:
        roles = build_roles(port=80, python="python")
        assert [role.name for role in roles] == ["api", "worker", "bot"]

    def test_bot_can_be_excluded(self) -> None:
        """Без токена бот упал бы на старте и перезапускался бесконечно."""
        roles = build_roles(port=80, python="python", include_bot=False)
        assert [role.name for role in roles] == ["api", "worker"]

    def test_api_binds_given_port(self) -> None:
        api = build_roles(port=8080, python="python")[0]
        assert "invora.api.app:app" in api.argv
        assert api.argv[api.argv.index("--port") + 1] == "8080"
        assert api.argv[api.argv.index("--host") + 1] == "0.0.0.0"  # noqa: S104

    def test_worker_and_bot_use_module_entrypoints(self) -> None:
        roles = {role.name: role for role in build_roles(port=80, python="python")}
        assert roles["worker"].argv[-1] == "invora.workers.main"
        assert roles["bot"].argv[-1] == "invora.bot.app"

    def test_project_root_is_repo_root(self) -> None:
        """PYTHONPATH считается от корня репозитория, а не от cwd."""
        assert (PROJECT_ROOT / "src" / "invora").is_dir()
        assert (PROJECT_ROOT / "amvera.yml").is_file()


class TestStartupGate:
    """Проверка настроек до запуска ролей.

    Без неё опасное сочетание настроек выглядело бы так: воркер выходит
    с кодом 2, супервизор перезапускает его каждые три секунды, HTTP-сервер
    отвечает, инвойсы создаются — а цепь не читает никто, и платежи
    не находятся. Тихий отказ в самой дорогой форме.
    """

    def test_dangerous_configuration_refuses_to_start(self) -> None:
        from scripts.run_all import check_before_start

        settings = Settings(
            secret_key=SecretBox.generate_key(),
            env="production",
            tron_network="nile",
            tron_test_token_contract="TXYZopYRdj2D9XRtbG411XZZ3kM5VkAeBf",
        )
        assert check_before_start(settings) == 1

    def test_clean_configuration_allows_start(self) -> None:
        from scripts.run_all import check_before_start

        settings = Settings(
            secret_key=SecretBox.generate_key(), tron_rpc_urls=["https://tron.test"]
        )
        assert check_before_start(settings) == 0

    def test_production_on_sqlite_refuses_to_start(self) -> None:
        from scripts.run_all import check_before_start

        settings = Settings(
            secret_key=SecretBox.generate_key(),
            env="production",
            database_url="sqlite+aiosqlite:///./.dev/gate.db",
            tron_rpc_urls=["https://tron.test"],
        )
        assert check_before_start(settings) == 1


class TestSupervisor:
    def _supervisor(self, processes: list[FakeProcess], **kwargs) -> tuple[Supervisor, list]:
        started: list[list[str]] = []

        def spawn(argv, env):  # noqa: ANN001, ARG001
            started.append(argv)
            return processes[len(started) - 1]

        roles = [
            Role(name="api", argv=["python", "api"]),
            Role(name="worker", argv=["python", "worker"]),
        ]
        supervisor = Supervisor(
            roles=roles, spawn=spawn, sleep=lambda _delay: None, **kwargs
        )
        return supervisor, started
    def test_start_all_spawns_every_role(self) -> None:
        supervisor, started = self._supervisor([FakeProcess(), FakeProcess()])
        supervisor.start_all()
        assert started == [["python", "api"], ["python", "worker"]]
        assert set(supervisor.children) == {"api", "worker"}

    def test_wait_reports_exited_process(self) -> None:
        alive = FakeProcess()
        dead = FakeProcess(exit_code=1)
        supervisor, _ = self._supervisor([alive, dead])
        supervisor.start_all()

        assert supervisor.wait_any_exit() == "worker"
        # Упавший убран из отслеживания, живой остался.
        assert set(supervisor.children) == {"api"}

    def test_wait_returns_none_when_stopping(self) -> None:
        supervisor, _ = self._supervisor([FakeProcess(), FakeProcess()])
        supervisor.start_all()
        supervisor.stopping = True

        assert supervisor.wait_any_exit() is None

    def test_stop_all_terminates_children(self) -> None:
        first, second = FakeProcess(), FakeProcess()
        supervisor, _ = self._supervisor([first, second])
        supervisor.start_all()

        supervisor.stop_all()

        assert first.terminated is True
        assert second.terminated is True
        assert supervisor.children == {}

    def test_run_restarts_exited_role(self) -> None:
        """Процесс упал — супервизор обязан поднять его снова."""
        # Три процесса: два начальных и один на перезапуск.
        processes = [FakeProcess(exit_code=0) for _ in range(4)]
        supervisor, started = self._supervisor(processes)

        sleeps: list[float] = []

        def fake_sleep(delay: float) -> None:
            sleeps.append(delay)
            if len(sleeps) >= 2:
                # Останавливаем цикл, иначе он бесконечен.
                supervisor.stopping = True

        supervisor.sleep = fake_sleep
        supervisor.run()

        assert len(started) >= 3
        assert len(sleeps) >= 2  # была пауза перед перезапуском

    def test_run_stops_all_on_exit(self) -> None:
        processes = [FakeProcess(exit_code=0) for _ in range(3)]
        supervisor, _ = self._supervisor(processes)
        supervisor.stopping = True

        supervisor.run()

        assert supervisor.children == {}
        assert all(process.terminated for process in processes[:2])


class TestHangWatchdog:
    """Зависшую роль супервизор обязан перезапустить.

    Обычная проверка «процесс завершился» этого не ловит: зависший процесс
    жив для операционной системы. На живом использовании это выглядело так:
    бот не отвечает, а панель хостинга показывает работающее приложение.
    """

    def _supervisor(self, scratch_dir: Path, **kwargs) -> Supervisor:  # noqa: ANN003
        roles = [Role(name="bot", argv=["python", "bot"])]
        return Supervisor(
            roles=roles,
            spawn=lambda argv, env: FakeProcess(),  # noqa: ANN001, ARG005
            sleep=lambda _delay: None,
            heartbeat_dir=scratch_dir,
            **kwargs,
        )

    def _beat(self, supervisor: Supervisor, name: str, age: float) -> None:
        path = supervisor.heartbeat_file(name)
        path.write_text(str(supervisor.monotonic() - age), encoding="utf-8")

    def test_fresh_heartbeat_is_not_a_hang(self, scratch_dir: Path) -> None:
        supervisor = self._supervisor(scratch_dir)
        supervisor.start_all()
        self._beat(supervisor, "bot", age=5.0)

        assert supervisor.hung_role() is None

    def test_stale_heartbeat_means_the_role_is_restarted(
        self, scratch_dir: Path
    ) -> None:
        supervisor = self._supervisor(scratch_dir)
        supervisor.start_all()
        self._beat(supervisor, "bot", age=200.0)

        assert supervisor.hung_role() == "bot"
        assert supervisor.wait_any_exit() == "bot"
        # Зависшую роль именно убивают: сама она не выйдет.
        assert supervisor.children == {}

    def test_missing_heartbeat_is_not_a_hang(self, scratch_dir: Path) -> None:
        """Роль могла только что запуститься: файл пишется раз в десять секунд."""
        supervisor = self._supervisor(scratch_dir)
        supervisor.start_all()

        assert supervisor.heartbeat_age("bot") is None
        assert supervisor.hung_role() is None

    def test_start_passes_its_own_heartbeat_file(self, scratch_dir: Path) -> None:
        """У каждой роли свой файл, и старый удаляется при запуске."""
        seen: dict[str, str] = {}

        def spawn(argv, env):  # noqa: ANN001, ARG001
            seen.update(env)
            return FakeProcess()

        supervisor = Supervisor(
            roles=[Role(name="bot", argv=["python", "bot"])],
            spawn=spawn,
            sleep=lambda _delay: None,
            heartbeat_dir=scratch_dir,
        )
        supervisor.heartbeat_file("bot").write_text("вчерашняя отметка", encoding="utf-8")

        supervisor.start_all()

        assert seen[HEARTBEAT_ENV] == str(scratch_dir / "bot.beat")
        assert not (scratch_dir / "bot.beat").exists(), "старая отметка осталась"
