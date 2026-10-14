"""Печать отпечатка кода — для сравнения с тем, что работает на сервере.

Запуск из корня репозитория:

    python scripts/code_fingerprint.py

Отпечаток считается по тем же файлам и тем же способом, что и в приложении.
Сравните его с ответом `/version` на сервере: совпал — там ровно этот код,
не совпал — сервер собрал что-то другое, и дальше надо разбираться
со сборкой, а не с кодом.
"""

from __future__ import annotations

import subprocess  # noqa: S404 — только чтение, без пользовательских данных
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT / "src"))

from invora.core.version import code_fingerprint  # noqa: E402


def git_commit() -> str:
    """Номер коммита рабочей копии — для наглядности, не обязателен."""
    try:
        result = subprocess.run(  # noqa: S603
            ["git", "rev-parse", "--short", "HEAD"],  # noqa: S607
            cwd=PROJECT_ROOT,
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return ""
    return result.stdout.strip() if result.returncode == 0 else ""


def main() -> int:
    fingerprint = code_fingerprint()
    commit = git_commit()
    print(f"отпечаток кода: {fingerprint}")
    if commit:
        print(f"коммит рабочей копии: {commit}")
    print()
    print("Сравните с ответом GET /version на сервере.")
    print("Совпало — на сервере этот код. Не совпало — собрано другое.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
