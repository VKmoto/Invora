"""Тесты упаковки и манифеста развёртывания.

Amvera ставит зависимости из `requirements.txt`, а не из `pyproject.toml`.
Если добавить зависимость в один файл и забыть второй, приложение соберётся
успешно и упадёт на старте — именно такой дрейф здесь и ловится.

Отдельная проверка — наличие драйвера `asyncpg`: без него DSN
`postgresql+asyncpg://` не работает вовсе, а продовая база именно такая.
"""

from __future__ import annotations

import importlib.util
import tomllib
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
PYPROJECT = ROOT / "pyproject.toml"
REQUIREMENTS = ROOT / "requirements.txt"
AMVERA = ROOT / "amvera.yml"


def pyproject() -> dict:
    return tomllib.loads(PYPROJECT.read_text(encoding="utf-8"))


def requirement_names() -> set[str]:
    """Имена пакетов без версий и extras."""
    names: set[str] = set()
    for line in REQUIREMENTS.read_text(encoding="utf-8").splitlines():
        entry = line.strip()
        if not entry or entry.startswith("#"):
            continue
        name = entry.split(";")[0]
        for separator in (">=", "==", "~=", "<", ">", "["):
            name = name.split(separator)[0]
        names.add(name.strip().lower())
    return names


def dependency_names() -> set[str]:
    names: set[str] = set()
    for entry in pyproject()["project"]["dependencies"]:
        name = entry
        for separator in (">=", "==", "~=", "<", ">", "["):
            name = name.split(separator)[0]
        names.add(name.strip().lower())
    return names


class TestPostgresDriver:
    def test_asyncpg_is_installed(self) -> None:
        assert importlib.util.find_spec("asyncpg") is not None, (
            "без asyncpg DSN postgresql+asyncpg:// не работает"
        )

    def test_asyncpg_is_declared(self) -> None:
        assert "asyncpg" in dependency_names()

    def test_asyncpg_is_in_requirements(self) -> None:
        assert "asyncpg" in requirement_names()


class TestRequirementsMatchPyproject:
    def test_every_runtime_dependency_is_listed(self) -> None:
        missing = dependency_names() - requirement_names()
        assert missing == set(), (
            f"зависимости есть в pyproject, но не в requirements.txt: {sorted(missing)}. "
            "Amvera ставит пакеты из requirements.txt, поэтому сборка пройдёт, "
            "а приложение упадёт"
        )

    def test_bot_dependency_is_present(self) -> None:
        """Бот живёт в том же приложении, значит aiogram обязан быть в списке."""
        assert "aiogram" in requirement_names()

    def test_no_duplicate_entries(self) -> None:
        entries = [
            line.strip()
            for line in REQUIREMENTS.read_text(encoding="utf-8").splitlines()
            if line.strip() and not line.strip().startswith("#")
        ]
        assert len(entries) == len(set(entries))


class TestAmveraManifest:
    def test_manifest_exists(self) -> None:
        assert AMVERA.is_file()

    def test_declares_python_and_pip(self) -> None:
        text = AMVERA.read_text(encoding="utf-8")
        assert "environment: python" in text
        assert "name: pip" in text

    def test_build_uses_requirements(self) -> None:
        assert "requirements.txt" in AMVERA.read_text(encoding="utf-8")

    def test_run_uses_supervisor(self) -> None:
        """Amvera запускает один процесс — три роли поднимает супервизор."""
        assert "scripts/run_all.py" in AMVERA.read_text(encoding="utf-8")
        assert (ROOT / "scripts" / "run_all.py").is_file()

    def test_container_port_matches_supervisor_default(self) -> None:
        """Расхождение портов дало бы приложение, которое «успешно» не отвечает."""
        from scripts.run_all import build_roles

        text = AMVERA.read_text(encoding="utf-8")
        declared = None
        for line in text.splitlines():
            if line.strip().startswith("containerPort:"):
                declared = line.split(":", 1)[1].strip()
        assert declared is not None

        # Порт по умолчанию в супервизоре — 80 (см. run_all.main).
        default_port = 80
        assert int(declared) == default_port
        api = build_roles(port=default_port, python="python")[0]
        assert api.argv[api.argv.index("--port") + 1] == str(default_port)


class TestSecretsStayOutOfRepository:
    @pytest.mark.parametrize(
        "path", [".env.example", "amvera.yml", "requirements.txt", "docs/DEPLOY.md"]
    )
    def test_no_secret_looking_values(self, path: str) -> None:
        """В отслеживаемых файлах не должно быть похожего на реальные секреты."""
        text = (ROOT / path).read_text(encoding="utf-8")
        # Telegram bot token: 8-10 цифр, двоеточие, 35 символов
        import re

        assert not re.search(r"\b\d{8,10}:[A-Za-z0-9_-]{35}\b", text), (
            f"{path}: похоже на настоящий токен бота"
        )
        # Ключ TronGrid — UUID
        assert not re.search(
            r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b", text
        ), f"{path}: похоже на настоящий ключ"

    def test_env_file_is_ignored(self) -> None:
        ignored = (ROOT / ".gitignore").read_text(encoding="utf-8")
        assert ".env" in ignored
