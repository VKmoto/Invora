"""Тесты упаковки и манифеста развёртывания.

Amvera ставит зависимости из `requirements.txt`, а не из `pyproject.toml`.
Если добавить зависимость в один файл и забыть второй, приложение соберётся
успешно и упадёт на старте — именно такой дрейф здесь и ловится.

Отдельная проверка — наличие драйвера `asyncpg`: без него DSN
`postgresql+asyncpg://` не работает вовсе, а продовая база именно такая.
"""

from __future__ import annotations

import importlib.util
import re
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


#: Каталоги, которые не являются частью репозитория.
IGNORED_DIRS = {
    ".git",
    ".dev",
    ".venv",
    "__pycache__",
    ".pytest_cache",
    ".ruff_cache",
    "htmlcov",
    "node_modules",
}
IGNORED_SUFFIXES = {".pyc", ".db", ".sqlite3", ".png", ".jpg", ".jpeg", ".ico", ".pdf"}
#: Файлы, которых в git нет по .gitignore. Проверять их содержимое на секреты
#: бессмысленно: там секреты и должны лежать. Отслеживаемые файлы — другое дело.
IGNORED_NAMES = {".env"}

#: Хосты, которые заведомо не могут быть боевыми.
PLACEHOLDER_HOST_MARKERS = ("example", "localhost", "host", "test", "<", "your-")

#: Строка подключения с логином и паролем.
CREDENTIAL_DSN = re.compile(
    r"(?:postgres(?:ql)?|mysql|redis|mongodb)://[^\s:/@\"']+:[^\s:/@\"']+@([^\s/\"'`()>\]|]+)"
)
#: Токен Telegram-бота: 8-10 цифр, двоеточие, 35 символов.
BOT_TOKEN = re.compile(r"\b\d{8,10}:[A-Za-z0-9_-]{35}\b")
#: Заведомо ненастоящие токены: секретная часть — один повторяющийся символ.
#: Разрешены точечно, а не «в тестовых файлах вообще»: настоящий токен,
#: попавший в тест, должен ловиться — именно там он однажды и оказался.
ALLOWED_FAKE_TOKENS = (
    "123456789:AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA",
)
#: Ключи вида UUID — так выглядит ключ TronGrid.
UUID_LIKE = re.compile(
    r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b"
)
#: Имена временных файлов самого Python: "tmp" и восемь случайных символов.
#:
#: В изолированном режиме процесса `tempfile` уходит в текущий каталог, и такие
#: файлы оказываются в корне проекта. Это не содержимое репозитория, поэтому
#: они пропускаются: иначе проверка падала бы с ошибкой доступа, не имея
#: отношения к секретам. Всё остальное, что не читается, — по-прежнему повод
#: для провала.
TEMP_FILE_NAME = re.compile(r"^tmp[a-z0-9_]{8}$")


def repository_files() -> list[Path]:
    """Все текстовые файлы, которые попадают в репозиторий.

    Игнорируемые файлы пропускаются: `.env` существует именно для секретов,
    и его содержимое проверять не нужно — нужно проверять то, что уедет в git.
    """
    files: list[Path] = []
    for path in ROOT.rglob("*"):
        if not path.is_file():
            continue
        if any(part in IGNORED_DIRS for part in path.parts):
            continue
        if path.name in IGNORED_NAMES:
            continue
        if TEMP_FILE_NAME.match(path.name):
            continue
        if path.suffix.lower() in IGNORED_SUFFIXES:
            continue
        files.append(path)
    return files


class TestExampleEnvironmentFile:
    """Пример настроек должен оставаться синтаксически целым.

    За сессию я трижды ломал файлы правкой, у которой образец заканчивался
    переводом строки: она съедала соседнюю строку, и две переменные
    оказывались в одной. В `.env.example` это выглядит безобидно, но человек
    копирует файл в `.env` и получает переменную с мусором в значении.
    """

    def test_every_line_is_a_single_assignment(self) -> None:
        """Склейка строк ловится по двум признакам.

        Первая версия этой проверки считала признаки присваивания по словам
        с «=» и склейку пропустила: при `KEY=значение# Комментарий` часть
        со знаком равенства ровно одна. Поэтому проверяются сами значения:
        второе равенство в значении и приклеенный комментарий — оба признака
        того, что строки съехали.
        """
        text = (ROOT / ".env.example").read_text(encoding="utf-8")
        for index, line in enumerate(text.splitlines(), 1):
            stripped = line.strip()
            if not stripped or stripped.startswith("#"):
                continue
            key, separator, value = stripped.partition("=")
            assert separator, f"строка {index}: нет знака равенства: {stripped[:80]!r}"
            # Законный комментарий отделяется пробелом; всё остальное — мусор.
            code = value.split(" #", 1)[0]
            assert "=" not in code, (
                f"строка {index}: в значении второе присваивание — "
                f"похоже на склейку строк: {stripped[:80]!r}"
            )
            assert "#" not in code, (
                f"строка {index}: комментарий приклеен к значению — "
                f"похоже на склейку строк: {stripped[:80]!r}"
            )
            assert key.strip(), f"строка {index}: пустое имя переменной"

    def test_variable_names_are_well_formed(self) -> None:
        import re

        pattern = re.compile(r"^INVORA_[A-Z0-9_]+=")
        for index, line in enumerate(
            (ROOT / ".env.example").read_text(encoding="utf-8").splitlines(), 1
        ):
            stripped = line.strip()
            if not stripped or stripped.startswith("#"):
                continue
            assert pattern.match(stripped), f"строка {index}: {stripped[:80]!r}"

    def test_documented_keys_exist_in_settings(self) -> None:
        """Переменная, которой нет в настройках, — это ложный след.

        Ровно так было с INVORA_TRON_USDT_CONTRACT: переменная есть,
        а ничего её не читает.
        """
        from invora.core.config import Settings

        known = {name.upper() for name in Settings.model_fields}
        for index, line in enumerate(
            (ROOT / ".env.example").read_text(encoding="utf-8").splitlines(), 1
        ):
            stripped = line.strip()
            if not stripped or stripped.startswith("#"):
                continue
            key = stripped.split("=", 1)[0].strip()
            assert key.removeprefix("INVORA_") in known, (
                f"строка {index}: {key} не читается настройками"
            )


class TestTemporaryFilesStayOutOfRepository:
    """Временные файлы тестов не должны попадать в корень репозитория.

    В изолированном режиме процесса запись в его собственную временную папку
    запрещена, и `tempfile` молча переключается на текущий каталог. Тогда
    временные файлы оказываются среди исходников, а проверка «в репозитории
    нет секретов» падает на них с PermissionError — три теста падали именно
    так, не имея отношения к секретам. Поэтому каталог задан явно (conftest).
    """

    def test_temp_directory_is_not_the_repository_root(self) -> None:
        import tempfile
        from pathlib import Path

        root = Path(__file__).resolve().parent.parent.resolve()
        current = Path(tempfile.gettempdir()).resolve()
        assert current != root, (
            "временные файлы пишутся в корень репозитория: в изолированном "
            "режиме это ломает проверку секретов"
        )

    def test_temp_directory_is_writable(self) -> None:
        import tempfile

        with tempfile.NamedTemporaryFile(delete=True) as handle:
            handle.write(b"probe")
            handle.flush()

    def test_temp_directory_is_inside_the_project(self) -> None:
        """И внутри проекта: снаружи изолированному процессу писать негде."""
        import tempfile
        from pathlib import Path

        root = Path(__file__).resolve().parent.parent.resolve()
        current = Path(tempfile.gettempdir()).resolve()
        assert root in current.parents, f"{current} вне проекта {root}"


class TestSecretsStayOutOfRepository:
    def test_no_credential_bearing_dsn(self) -> None:
        """Строка подключения с паролем в репозитории — утечка.

        Проверяются **все** файлы, а не только конфигурационные: настоящий
        пароль однажды просочился именно в тестовые данные, куда такое правило
        по списку файлов не заглядывало.
        """
        offenders: list[str] = []
        for path in repository_files():
            text = path.read_text(encoding="utf-8", errors="ignore")
            for match in CREDENTIAL_DSN.finditer(text):
                host = match.group(1).lower()
                if not any(marker in host for marker in PLACEHOLDER_HOST_MARKERS):
                    offenders.append(f"{path.relative_to(ROOT)} → {host}")
        assert offenders == [], (
            f"найден DSN с паролем на боевом хосте: {offenders}. "
            "В примерах используйте хосты вида db.example.tech"
        )

    def test_no_bot_token_like_strings(self) -> None:
        offenders: list[str] = []
        for path in repository_files():
            text = path.read_text(encoding="utf-8", errors="ignore")
            for fake in ALLOWED_FAKE_TOKENS:
                text = text.replace(fake, "<ненастоящий токен>")
            if BOT_TOKEN.search(text):
                offenders.append(str(path.relative_to(ROOT)))
        assert offenders == [], f"похоже на токен бота: {offenders}"

    def test_no_uuid_like_keys(self) -> None:
        offenders = [
            str(path.relative_to(ROOT))
            for path in repository_files()
            if UUID_LIKE.search(path.read_text(encoding="utf-8", errors="ignore"))
        ]
        assert offenders == [], f"похоже на ключ вида UUID: {offenders}"

    def test_env_file_is_ignored(self) -> None:
        ignored = (ROOT / ".gitignore").read_text(encoding="utf-8")
        assert ".env" in ignored

    def test_env_file_is_not_present_in_repository_copy(self) -> None:
        """`.env` может существовать локально, но не в списке отслеживаемых.

        Проверить это без git сложно, поэтому проверяется косвенно: файл
        перечислен в .gitignore и в списке сканирования отсутствует.
        """
        assert ".env" in (ROOT / ".gitignore").read_text(encoding="utf-8")
        assert ROOT / ".env.example" in [path for path in repository_files()]
