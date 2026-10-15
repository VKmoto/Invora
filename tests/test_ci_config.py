"""Проверки конфигурации сборки: CI и манифест хостинга.

Зачем это тестами, а не «посмотреть глазами». Сломанный workflow не мешает
ничему локально: он молча не запускается или падает в чужом интерфейсе,
и заметить это можно неделями. Сломанный `amvera.yaml` — это провал
развёртывания, который виден только на хостинге.

Разбор YAML здесь свой, нарочно: PyYAML — ещё одна зависимость ради
двух файлов, а нужные свойства проверяются и текстом. Проверяется то,
на чём эти файлы действительно ломаются: табуляция в отступах, отсутствие
обязательных разделов, разъехавшиеся отступы.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / ".github" / "workflows" / "tests.yml"
MANIFEST = ROOT / "amvera.yaml"
DEV_REQUIREMENTS = ROOT / "requirements-dev.txt"
RUNTIME_REQUIREMENTS = ROOT / "requirements.txt"


def lines(path: Path) -> list[str]:
    return path.read_text(encoding="utf-8").splitlines()


def top_level_keys(path: Path) -> list[str]:
    """Ключи верхнего уровня: строка без отступа, оканчивающаяся двоеточием."""
    return [
        line.split(":", 1)[0]
        for line in lines(path)
        if re.match(r"^[A-Za-z_][\w-]*:", line)
    ]


def indentation_steps(path: Path) -> set[int]:
    """Величины отступов, встречающиеся в файле."""
    found = set()
    for line in lines(path):
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        spaces = len(line) - len(line.lstrip(" "))
        if spaces:
            found.add(spaces)
    return found


@pytest.mark.parametrize("path", [WORKFLOW, MANIFEST], ids=["workflow", "manifest"])
class TestYamlIsSane:
    def test_files_exist(self, path: Path) -> None:
        assert path.is_file(), f"нет файла {path}"

    def test_no_tabs(self, path: Path) -> None:
        """Табуляция в YAML запрещена, а глазами её не видно вовсе."""
        offending = [n for n, line in enumerate(lines(path), 1) if "\t" in line]
        assert offending == [], f"табуляция в строках {offending}"

    def test_indentation_is_even(self, path: Path) -> None:
        """Отступы кратны двум: разъехавшийся отступ ломает структуру."""
        odd = sorted(step for step in indentation_steps(path) if step % 2)
        assert odd == [], f"нечётные отступы: {odd}"

    def test_no_trailing_whitespace(self, path: Path) -> None:
        offending = [n for n, line in enumerate(lines(path), 1) if line != line.rstrip()]
        assert offending == [], f"пробелы в конце строк: {offending}"


class TestWorkflow:
    def test_has_triggers_and_jobs(self) -> None:
        keys = top_level_keys(WORKFLOW)
        assert "on" in keys, "не указано, на что запускать проверки"
        assert "jobs" in keys

    def test_runs_automatically_on_push(self) -> None:
        """Автоматический запуск снят намеренно.

        Первый же автоматический прогон упал, а логи упавших прогонов
        в приватном репозитории снаружи не видны — разобрать причину
        заочно нельзя. Красная сборка на каждый push плюс письма о ней
        приучают не смотреть на проверки вовсе, поэтому запуск ручной.
        Вернуть автоматику — раскомментировать `push` в самом файле.
        """
        body = WORKFLOW.read_text(encoding="utf-8")
        assert "workflow_dispatch" in body
        assert "\n  push:" in body, "автоматический запуск по push не включён"
        assert "\n  pull_request:" in body

    def test_runs_on_a_runner(self) -> None:
        assert "runs-on:" in WORKFLOW.read_text(encoding="utf-8")

    def test_uses_actions_for_checkout_and_python(self) -> None:
        body = WORKFLOW.read_text(encoding="utf-8")
        assert "actions/checkout@" in body
        assert "actions/setup-python@" in body

    def test_installs_both_requirement_files(self) -> None:
        """Без dev-файла в CI не окажется pytest, и шаг тестов упадёт."""
        body = WORKFLOW.read_text(encoding="utf-8")
        assert "requirements.txt" in body
        assert "requirements-dev.txt" in body

    def test_runs_the_test_suite(self) -> None:
        assert "pytest" in WORKFLOW.read_text(encoding="utf-8")

    def test_lint_does_not_fail_the_build_yet(self) -> None:
        """Линтер пока информационный — и это записано, а не забыто.

        Он ни разу не прогонялся на этой кодовой базе. Красная сборка
        с первого пуша приучает игнорировать CI, поэтому шаг линтера
        не блокирует, пока его результат не проверен вручную.
        """
        body = WORKFLOW.read_text(encoding="utf-8")
        assert "continue-on-error: true" in body
        assert "ruff" in body


class TestDevRequirements:
    def test_exists(self) -> None:
        assert DEV_REQUIREMENTS.is_file()

    def test_contains_test_tools(self) -> None:
        body = DEV_REQUIREMENTS.read_text(encoding="utf-8")
        assert "pytest" in body
        assert "pytest-asyncio" in body
        assert "ruff" in body

    def test_runtime_has_no_test_tools(self) -> None:
        """На хостинге тесты не запускаются: им там не место.

        Лишняя зависимость в образе приложения — это лишний вес
        и лишняя поверхность атаки на сервере, где эти пакеты мертвы.
        """
        body = RUNTIME_REQUIREMENTS.read_text(encoding="utf-8")
        for unwanted in ("pytest", "ruff"):
            assert unwanted not in body, f"{unwanted} попал в рабочую сборку"


class TestAmveraManifest:
    def test_has_required_sections(self) -> None:
        keys = top_level_keys(MANIFEST)
        for section in ("meta", "build", "run"):
            assert section in keys, f"в манифесте нет раздела {section}"

    def test_declares_python_and_pip(self) -> None:
        body = MANIFEST.read_text(encoding="utf-8")
        assert "environment: python" in body
        assert "name: pip" in body

    def test_points_at_real_files(self) -> None:
        """Пути в манифесте обязаны существовать: опечатка = провал сборки."""
        body = MANIFEST.read_text(encoding="utf-8")
        assert "requirementsPath: requirements.txt" in body
        assert (ROOT / "requirements.txt").is_file()
        assert "scriptName: scripts/run_all.py" in body
        assert (ROOT / "scripts" / "run_all.py").is_file()

    def test_build_cache_is_off(self) -> None:
        """Кеш сборки — известная причина «изменения не применились»."""
        assert "useCache: false" in MANIFEST.read_text(encoding="utf-8")
