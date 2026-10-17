"""Расшифровать список переменных из резервной копии (`env.enc`).

ЗАЧЕМ. В архиве лежит `env.enc` — переменные окружения, без которых сервис
не поднимется (подпись вебхуков, токен бота, адрес базы). Скрипт расшифровывает
его вашей парольной фразой и печатает пары `ИМЯ=значение`, готовые к переносу
в настройки нового хостинга.

ВНИМАНИЕ: вывод содержит секреты. Он печатается в терминал намеренно — иначе
перенести их некуда. Не сохраняйте вывод в файлы, не отправляйте в чаты
и закройте терминал после переноса.

ЗАПУСК:

    python scripts/decrypt_env.py env.enc
"""

from __future__ import annotations

import argparse
import getpass
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "src"))

from invora.services.backup import BackupError, decrypt_env  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("file", type=pathlib.Path, help="путь к env.enc")
    args = parser.parse_args(argv)

    if not args.file.is_file():
        print(f"нет файла: {args.file}", file=sys.stderr)
        return 2

    # Фраза спрашивается, а не берётся из окружения: скрипт запускают на новом
    # сервере, где окружения ещё нет. И она не попадает в историю команд.
    passphrase = getpass.getpass("парольная фраза копии: ")
    try:
        document = decrypt_env(
            args.file.read_text(encoding="ascii").strip(), passphrase=passphrase
        )
    except BackupError as exc:
        print(f"не удалось: {exc}", file=sys.stderr)
        return 1

    prefix = "INVORA_"
    for name in sorted(document):
        print(f"{prefix}{name.upper()}={document[name]}")
    print()
    print(f"переменных расшифровано: {len(document)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
