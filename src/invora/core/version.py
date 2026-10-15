"""Какая версия кода работает прямо сейчас.

ЗАЧЕМ ЭТО. «Amvera не забирает свежую версию» — жалоба, которую нельзя
ни подтвердить, ни опровергнуть, пока неизвестно, ЧТО именно собрано
на сервере. Смотреть на панель бесполезно: она показывает статус сборки,
а не то, какой коммит в ней оказался. В контейнер попадают только файлы,
без `.git`, поэтому спросить у самого приложения нечего — надо, чтобы оно
само себя опознало.

Два независимых признака:

1. **Номер коммита из окружения.** Если хостинг или вы задали переменную
   с хешем (`INVORA_BUILD_COMMIT` и родственные) — показываем её.
2. **Отпечаток кода.** SHA-256 по содержимому всех модулей пакета, посчитанный
   при запуске. Его можно посчитать и у себя в рабочей копии — и сравнить.
   Совпал — на сервере ровно тот код. Не совпал — расхождение видно
   без догадок.

Второй признак важнее первого: он не требует, чтобы кто-то не забыл
выставить переменную, и не может устареть.
"""

from __future__ import annotations

import hashlib
import os
from dataclasses import dataclass
from pathlib import Path

#: Переменные, в которых разные хостинги передают номер сборки.
COMMIT_ENV_VARS = (
    "INVORA_BUILD_COMMIT",
    "GIT_COMMIT",
    "SOURCE_COMMIT",
    "COMMIT_SHA",
    "GIT_SHA",
)

#: Ограничение длины: отпечаток должен читаться глазами и влезать в лог.
FINGERPRINT_LENGTH = 16

#: Что входит в отпечаток. НЕ ТОЛЬКО МОДУЛИ.
#:
#: Лендинг — это тоже код: разметка и стили лежат в пакете и попадают
#: на сервер вместе с ним. Пока учитывались одни `.py`, отпечаток
#: не менялся при правке вёрстки, и проверить «дошла ли свежая версия»
#: было нечем — а именно это первое, что хочется узнать после пересборки.
#: Обнаружено на живой работе: правили стили, пересобирали, и отпечаток
#: оставался прежним.
TRACKED_SUFFIXES = (".py", ".html", ".css", ".js")


def package_root() -> Path:
    """Корень пакета — тот же код, что исполняется сейчас."""
    return Path(__file__).resolve().parent.parent


def code_fingerprint(root: Path | None = None) -> str:
    """Отпечаток исходников пакета.

    Считается по содержимому файлов, а не по времени изменения: время
    различается при каждом клоне, и отпечаток был бы бесполезен. Файлы
    берутся отсортированными по относительному пути, поэтому результат
    не зависит от порядка обхода каталога.
    """
    base = root or package_root()
    digest = hashlib.sha256()
    files = sorted(
        path
        for path in base.rglob("*")
        if path.is_file()
        and path.suffix in TRACKED_SUFFIXES
        and "__pycache__" not in path.parts
    )
    for path in files:
        digest.update(path.relative_to(base).as_posix().encode("utf-8"))
        digest.update(b"\0")
        digest.update(path.read_bytes())
        digest.update(b"\0")
    return digest.hexdigest()[:FINGERPRINT_LENGTH]


def build_commit() -> str:
    """Номер коммита из окружения. Пустая строка — не задан."""
    for name in COMMIT_ENV_VARS:
        value = (os.environ.get(name) or "").strip()
        if value:
            return value
    return ""


@dataclass(frozen=True, slots=True)
class VersionInfo:
    fingerprint: str
    commit: str

    @property
    def marked(self) -> bool:
        return bool(self.commit)

    def as_dict(self) -> dict[str, str]:
        """Ответ для API. Пустое поле честнее выдуманного номера."""
        return {
            "fingerprint": self.fingerprint,
            "commit": self.commit or "не задан",
        }


def version_info(root: Path | None = None) -> VersionInfo:
    return VersionInfo(fingerprint=code_fingerprint(root), commit=build_commit())
