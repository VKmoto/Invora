"""Запуск API, воркеров и бота одним процессом.

Amvera запускает на приложение один процесс, а ролей три: HTTP-сервер,
фоновые циклы и бот. Пока бюджет минимальный, держим их вместе и перезапускаем
упавшие — три отдельных приложения дороже и сложнее в сопровождении.

Обратная сторона решения честно зафиксирована: это единая точка отказа.
Падение процесса уносит все роли, зато не остаётся ситуации, когда API
принимает инвойсы, а воркеры не читают цепь и платежи никто не находит.
Когда появится бюджет, роли стоит разнести.

`PYTHONPATH` выставляется на `src` относительно корня репозитория: на Amvera
пакет не устанавливается, а Amvera собирает зависимости из `requirements.txt`.
"""

from __future__ import annotations

import logging
import os
import signal
import subprocess  # noqa: S404 — запуск своих же ролей, не пользовательских команд
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path

logger = logging.getLogger("invora.supervisor")

#: Через сколько секунд поднимать упавший процесс.
RESTART_DELAY_SECONDS = 3.0
#: Как часто проверять состояние процессов.
POLL_INTERVAL_SECONDS = 0.5
PROJECT_ROOT = Path(__file__).resolve().parents[1]


@dataclass(frozen=True, slots=True)
class Role:
    name: str
    argv: list[str]


def build_roles(
    *,
    port: int,
    python: str | None = None,
    project_root: Path | None = None,
    include_bot: bool = True,
    only: set[str] | None = None,
) -> list[Role]:
    """Собрать команды ролей.

    Бот включается, только если задан его токен: без токена он упадёт на
    старте и супервизор будет перезапускать его бесконечно.

    `only` оставляет перечисленные роли. Зачем это нужно: роли масштабируются
    по-разному. Читателей цепи может понадобиться несколько, а HTTP-сервер —
    один, и наоборот; при разборе инцидента бывает нужно поднять только API,
    чтобы он не трогал цепь. Без такой возможности единственным способом
    остаётся правка кода перед запуском.
    """
    interpreter = python or sys.executable
    roles = [
        Role(
            name="api",
            argv=[
                interpreter,
                "-m",
                "uvicorn",
                "invora.api.app:app",
                "--host",
                "0.0.0.0",  # noqa: S104 — контейнер, снаружи только через Amvera
                "--port",
                str(port),
                "--no-access-log",
            ],
        ),
        Role(name="worker", argv=[interpreter, "-m", "invora.workers.main"]),
        *(
            [Role(name="bot", argv=[interpreter, "-m", "invora.bot.app"])]
            if include_bot
            else []
        ),
    ]
    if not only:
        return roles
    known = {role.name for role in roles}
    unknown = only - known - {"bot"}
    if unknown:
        # Опечатка в списке ролей не должна молча оставить приложение без
        # воркеров: снаружи это выглядит как «сервис жив, а платежи не идут».
        raise ValueError(f"неизвестные роли: {', '.join(sorted(unknown))}")
    selected = [role for role in roles if role.name in only]
    if not selected:
        raise ValueError("список ролей пуст: запускать нечего")
    return selected


@dataclass
class Supervisor:
    roles: list[Role]
    env: dict[str, str] = field(default_factory=dict)
    spawn: object | None = None
    sleep: object = time.sleep
    restart_delay: float = RESTART_DELAY_SECONDS
    children: dict[str, object] = field(default_factory=dict)
    stopping: bool = False

    def _start(self, role: Role) -> None:
        spawn = self.spawn or subprocess.Popen  # noqa: S603
        logger.info("запускаю %s", role.name)
        self.children[role.name] = spawn(role.argv, env=self.env)  # type: ignore[operator]

    def start_all(self) -> None:
        for role in self.roles:
            self._start(role)

    def wait_any_exit(self) -> str | None:
        """Дождаться завершения любого процесса. Возвращает имя упавшего.

        Возвращает None, если все процессы живы, а супервизор останавливается.
        """
        while not self.stopping:
            for name, process in list(self.children.items()):
                if process.poll() is not None:  # type: ignore[attr-defined]
                    self.children.pop(name, None)
                    return name
            self.sleep(POLL_INTERVAL_SECONDS)  # type: ignore[operator]
        return None

    def stop_all(self) -> None:
        self.stopping = True
        for name, process in list(self.children.items()):
            logger.info("останавливаю %s", name)
            try:
                process.terminate()  # type: ignore[attr-defined]
            except Exception:  # noqa: BLE001 — процесс мог уже умереть
                logger.debug("не удалось остановить %s", name)
        deadline = time.monotonic() + 10
        for name, process in list(self.children.items()):
            remaining = max(0.0, deadline - time.monotonic())
            try:
                process.wait(timeout=remaining)  # type: ignore[attr-defined]
            except Exception:  # noqa: BLE001
                logger.warning("%s не остановился сам, убиваю", name)
                try:
                    process.kill()  # type: ignore[attr-defined]
                except Exception:  # noqa: BLE001
                    pass
        self.children.clear()

    def run(self) -> int:
        self.start_all()
        try:
            while True:
                exited = self.wait_any_exit()
                if exited is None:
                    break
                role = next((item for item in self.roles if item.name == exited), None)
                logger.error("процесс %s завершился, перезапускаю", exited)
                self.sleep(self.restart_delay)  # type: ignore[operator]
                if role is not None and not self.stopping:
                    self._start(role)
        finally:
            self.stop_all()
        return 0


def _install_signal_handlers(supervisor: Supervisor) -> None:
    def _handle(signum, _frame):  # noqa: ANN001
        logger.info("получен сигнал %s, останавливаюсь", signum)
        supervisor.stopping = True

    for name in ("SIGTERM", "SIGINT"):
        number = getattr(signal, name, None)
        if number is not None:
            try:
                signal.signal(number, _handle)
            except (ValueError, OSError):
                # Не главный поток или платформа без сигнала — не критично.
                logger.debug("не удалось повесить обработчик %s", name)


def check_before_start(settings: object) -> int:
    """Проверить настройки ДО запуска ролей. Вернуть 0, если можно стартовать.

    Зачем это здесь, а не только в ролях. Воркер при опасном сочетании настроек
    выходит с кодом 2 — и супервизор, увидев это, перезапускает его каждые три
    секунды. Бесконечно. Снаружи приложение при этом живо: HTTP-сервер отвечает,
    инвойсы создаются, а цепь не читает никто, и платежи не находятся.

    Это ровно тот тихий отказ, от которого проект защищается везде остальном,
    поэтому проверка делается один раз и дочерние процессы не запускаются вовсе.
    """
    from invora.core.config import get_settings
    from invora.core.preflight import Level, collect_issues, errors

    resolved = get_settings() if settings is None else settings
    needs_telegram = bool(getattr(resolved, "telegram_bot_token", ""))
    issues = collect_issues(resolved, needs_telegram=needs_telegram)
    for issue in issues:
        if issue.level is Level.ERROR:
            logger.error("%s", issue.message)
        else:
            logger.warning("%s", issue.message)
    if errors(issues):
        logger.error(
            "отказываюсь запускать приложение: настройки опасны (см. выше). "
            "Пока они такие, платежи не будут находиться"
        )
        return 1
    return 0


def main() -> int:
    logging.basicConfig(
        level=os.environ.get("INVORA_LOG_LEVEL", "INFO").upper(),
        format="%(asctime)s %(levelname)-7s %(name)s: %(message)s",
    )

    # PYTHONPATH нужен уже здесь: проверка настроек импортирует пакет.
    python_path = str(PROJECT_ROOT / "src")
    if python_path not in sys.path:
        sys.path.insert(0, python_path)

    if check_before_start(None) != 0:
        return 1

    port = int(os.environ.get("PORT", os.environ.get("INVORA_PORT", "80")))
    include_bot = bool(os.environ.get("INVORA_TELEGRAM_BOT_TOKEN"))

    env = dict(os.environ)
    existing = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = (
        f"{python_path}{os.pathsep}{existing}" if existing else python_path
    )

    only = {
        part.strip().lower()
        for part in os.environ.get("INVORA_ROLES", "").split(",")
        if part.strip()
    }
    try:
        roles = build_roles(port=port, include_bot=include_bot, only=only or None)
    except ValueError as exc:
        # Раньше супервизора: иначе опечатка выглядела бы как бесконечный
        # перезапуск ролей, которых нет.
        logger.error("роли заданы неверно: %s", exc)
        return 1
    supervisor = Supervisor(roles=roles, env=env)
    _install_signal_handlers(supervisor)
    logger.info("роли: %s", ", ".join(role.name for role in roles))
    return supervisor.run()


if __name__ == "__main__":
    raise SystemExit(main())
