"""Опознание версии: какой код работает на сервере.

Зачем это существует. «Хостинг не забирает свежую версию» — жалоба, которую
нельзя ни подтвердить, ни опровергнуть, пока неизвестно, ЧТО собрано.
Панель хостинга показывает статус сборки, а не её содержимое, а в контейнер
попадают файлы без `.git`. Поэтому приложение опознаёт себя само: отпечатком
по содержимому модулей и номером коммита из окружения.
"""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from invora.api.app import create_app
from invora.core.version import (
    COMMIT_ENV_VARS,
    build_commit,
    code_fingerprint,
    package_root,
    version_info,
)

#: Каталог для деревьев-образцов. Свой, а не `tmp_path`: временный каталог
#: pytest лежит в `.dev/tmp`, и в песочнице запись туда закрыта.
PROBE_ROOT = Path(__file__).resolve().parents[1] / ".dev" / "fingerprint-probe"


@pytest.fixture(autouse=True)
def clean_probe() -> None:
    shutil.rmtree(PROBE_ROOT, ignore_errors=True)
    PROBE_ROOT.mkdir(parents=True, exist_ok=True)
    yield
    shutil.rmtree(PROBE_ROOT, ignore_errors=True)


def _tree(name: str, *, body: str = "x = 1\n") -> Path:
    """Мини-пакет из двух модулей и служебного каталога кеша."""
    root = PROBE_ROOT / name
    (root / "pkg").mkdir(parents=True, exist_ok=True)
    (root / "pkg" / "a.py").write_text(body, encoding="utf-8")
    (root / "pkg" / "b.py").write_text("y = 2\n", encoding="utf-8")
    (root / "pkg" / "__pycache__").mkdir(exist_ok=True)
    (root / "pkg" / "__pycache__" / "a.cpython-312.pyc").write_bytes(b"cache")
    return root


class TestFingerprint:
    def test_same_tree_gives_same_fingerprint(self) -> None:
        first = code_fingerprint(_tree("one"))
        second = code_fingerprint(_tree("two"))

        assert first == second, "отпечаток зависит от пути, а не только от кода"

    def test_content_change_changes_fingerprint(self) -> None:
        before = code_fingerprint(_tree("one"))
        after = code_fingerprint(_tree("two", body="x = 2\n"))

        assert before != after

    def test_cache_files_are_ignored(self) -> None:
        """Кеш Python не должен влиять: он различается от запуска к запуску."""
        root = _tree("one")
        before = code_fingerprint(root)
        (root / "pkg" / "__pycache__" / "a.cpython-312.pyc").write_bytes(b"other")

        assert code_fingerprint(root) == before

    def test_rename_changes_fingerprint(self) -> None:
        """Имя файла входит в отпечаток: переименование — тоже изменение."""
        root = _tree("one")
        before = code_fingerprint(root)
        (root / "pkg" / "a.py").rename(root / "pkg" / "c.py")

        assert code_fingerprint(root) != before

    def test_real_package_is_covered(self) -> None:
        fingerprint = code_fingerprint()

        assert len(fingerprint) == 16
        assert int(fingerprint, 16) >= 0
        assert (package_root() / "core" / "version.py").is_file()
        # Отпечаток считается по пакету, а не по одному файлу.
        assert fingerprint != code_fingerprint(package_root() / "core")

    def test_landing_files_are_covered(self) -> None:
        """Разметка и стили входят в отпечаток: это тоже код.

        На живой работе вышло так: правили вёрстку, пересобирали приложение,
        а отпечаток не менялся — потому что считались одни модули Python.
        Проверить «дошла ли свежая версия» было нечем, а это первое, что
        нужно узнать после пересборки.
        """
        root = _tree("with-landing")
        before = code_fingerprint(root)

        (root / "pkg" / "index.html").write_text("<h1>Привет</h1>", encoding="utf-8")
        with_html = code_fingerprint(root)
        assert with_html != before, "разметка не влияет на отпечаток"

        (root / "pkg" / "style.css").write_text(".wrap{max-width:1px}", encoding="utf-8")
        assert code_fingerprint(root) != with_html, "стили не влияют на отпечаток"

    def test_landing_of_real_package_is_covered(self) -> None:
        """Проверка на настоящем пакете: лендинг лежит именно в нём."""
        static = package_root() / "static"
        assert (static / "index.html").is_file(), "лендинг пропал из пакета"
        assert (static / "style.css").is_file()
        assert code_fingerprint() != code_fingerprint(package_root() / "core")

    def test_unrelated_files_are_ignored(self) -> None:
        """Отпечаток не должен зависеть от того, что к коду не относится."""
        root = _tree("one")
        before = code_fingerprint(root)
        (root / "pkg" / "notes.txt").write_text("черновик", encoding="utf-8")
        (root / "pkg" / "data.json").write_text("{}", encoding="utf-8")

        assert code_fingerprint(root) == before


class TestCommit:
    def test_reads_first_known_variable(self, monkeypatch) -> None:
        for name in COMMIT_ENV_VARS:
            monkeypatch.delenv(name, raising=False)
        monkeypatch.setenv(COMMIT_ENV_VARS[-1], "last")

        assert build_commit() == "last"

    def test_prefers_the_most_specific_variable(self, monkeypatch) -> None:
        for name in COMMIT_ENV_VARS:
            monkeypatch.delenv(name, raising=False)
        monkeypatch.setenv(COMMIT_ENV_VARS[0], "specific")
        monkeypatch.setenv("GIT_COMMIT", "generic")

        assert build_commit() == "specific"

    def test_empty_means_not_set(self, monkeypatch) -> None:
        for name in COMMIT_ENV_VARS:
            monkeypatch.delenv(name, raising=False)

        assert build_commit() == ""
        assert version_info().as_dict()["commit"] == "не задан"

    def test_whitespace_is_not_a_commit(self, monkeypatch) -> None:
        for name in COMMIT_ENV_VARS:
            monkeypatch.delenv(name, raising=False)
        monkeypatch.setenv("INVORA_BUILD_COMMIT", "   ")

        assert build_commit() == ""


class TestEndpoint:
    @pytest.fixture
    def client(self) -> TestClient:
        with TestClient(create_app()) as test_client:
            yield test_client

    def test_version_is_served(self, client: TestClient) -> None:
        body = client.get("/version").json()

        assert body["fingerprint"] == code_fingerprint()
        assert "commit" in body

    def test_version_reports_missing_commit_honestly(
        self, client: TestClient, monkeypatch
    ) -> None:
        for name in COMMIT_ENV_VARS:
            monkeypatch.delenv(name, raising=False)

        assert client.get("/version").json()["commit"] == "не задан"

    def test_healthz_stays_minimal(self, client: TestClient) -> None:
        """Проверка живости не должна зависеть от чтения файлов.

        Её дёргает платформа, и она обязана отвечать быстро и всегда.
        Отпечаток кода для этого слишком дорог и к живости не относится.
        """
        assert client.get("/healthz").json() == {"status": "ok"}
