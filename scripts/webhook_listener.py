"""Локальный приёмник вебхуков для проверки доставки.

Зачем: главная ценность сервиса — подписанное событие, которое получает бот
мерчанта. Пока приёмника нет, проверить нечего. Скрипт закрывает две задачи:
показывает, что событие действительно доходит и что подпись сходится, и
служит рабочим примером приёма — проверка берётся из SDK, того же кода,
который мерчант копирует к себе.

Запуск:
    python scripts/webhook_listener.py --secret <секрет вебхука>
    python scripts/webhook_listener.py --secret <секрет> --port 9000
    python scripts/webhook_listener.py --secret <секрет> --fail-first 2

`--fail-first N` отвечает 500 на первые N запросов: так проверяются повторы
и итоговый отказ, не выключая приёмник руками. На 4xx повторов не бывает —
и это тоже видно в логе.

Работает на стандартной библиотеке: лишняя зависимость на машине с 8 ГБ
свободного диска ни к чему.

Приёмник слушает только `127.0.0.1` и только по http. Чтобы Invora могла
доставлять на него события, в `.env` нужно
`INVORA_WEBHOOK_ALLOW_LOCAL_TARGETS=true`; в проде этот режим запрещён
и не даст сервису запуститься.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from invora.sdk.webhooks import (  # noqa: E402
    DEFAULT_TOLERANCE_SECONDS,
    SignatureError,
    parse_signature_header,
    verify_signature,
)


def check(secret: str, header: str, body: bytes) -> tuple[bool, str]:
    """Проверить подпись и объяснить причину отказа человеческим языком."""
    try:
        parsed = parse_signature_header(header)
    except SignatureError as exc:
        return False, str(exc)

    if verify_signature(secret, body, header):
        return True, "ок"

    # Причина важна: «не совпало» из-за устаревшей метки и «не совпало»
    # из-за другого секрета — это разные проблемы у мерчанта.
    age = abs(int(time.time()) - parsed.timestamp)
    if age > DEFAULT_TOLERANCE_SECONDS:
        return False, f"подпись устарела на {age} с (допустимо {DEFAULT_TOLERANCE_SECONDS})"
    return False, "подпись не совпадает — проверьте секрет и что подписывается сырое тело"


class Handler(BaseHTTPRequestHandler):
    """Приёмник вебхуков.

    Настройки читаются через `type(self)`, а не через имя класса: иначе
    подкласс с другими настройками молча использовал бы базовые значения.
    На этом уже спотыкалась сквозная проверка — подпись сверялась пустым
    секретом, и правильный запрос получал 400.
    """

    secret = ""
    fail_first = 0
    received = 0
    verbose = True

    protocol_version = "HTTP/1.1"

    def log_message(self, fmt: str, *args) -> None:  # noqa: A002
        """Своё логирование: стандартное печатает время и мусор."""

    def _respond(self, code: int, text: str) -> None:
        payload = text.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def do_POST(self) -> None:  # noqa: N802
        settings = type(self)
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length) if length else b""
        settings.received += 1
        number = settings.received

        stamp = datetime.now().strftime("%H:%M:%S")
        print(f"\n[{stamp}] #{number} {self.path}  {length} байт")

        ok, reason = check(
            settings.secret, self.headers.get("X-Invora-Signature", ""), body
        )
        if not ok:
            print(f"  ПОДПИСЬ НЕ ПРОШЛА: {reason}")
            # 400, а не 500: повторять такое бессмысленно, и Invora на 4xx
            # повторов не делает — так и должно быть.
            self._respond(400, f"bad signature: {reason}")
            return

        event = self.headers.get("X-Invora-Event", "?")
        try:
            parsed = json.loads(body)
        except ValueError:
            print("  ТЕЛО НЕ JSON")
            self._respond(400, "body is not json")
            return

        print(f"  подпись верна, событие: {event}")
        if settings.verbose:
            print("  тело: " + json.dumps(parsed, ensure_ascii=False, indent=2)[:1200])

        if number <= settings.fail_first:
            # Нарочно 5xx: так проверяются повторы.
            print(f"  ОТВЕЧАЮ 500 (--fail-first {settings.fail_first}, запрос {number})")
            self._respond(500, "simulated failure")
            return

        self._respond(200, "ok")

    def do_GET(self) -> None:  # noqa: N802
        self._respond(200, "invora webhook listener")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Приёмник вебхуков Invora")
    parser.add_argument("--secret", required=True, help="секрет вебхука мерчанта")
    parser.add_argument("--port", type=int, default=9000, help="порт (по умолчанию 9000)")
    parser.add_argument("--host", default="127.0.0.1", help="адрес прослушивания")
    parser.add_argument(
        "--fail-first",
        type=int,
        default=0,
        help="ответить 500 на первые N запросов, чтобы проверить повторы",
    )
    parser.add_argument("--quiet", action="store_true", help="не печатать тело события")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    Handler.secret = args.secret
    Handler.fail_first = max(0, args.fail_first)
    Handler.verbose = not args.quiet

    server = ThreadingHTTPServer((args.host, args.port), Handler)
    url = f"http://{args.host}:{args.port}/invora/webhook"
    print("Приёмник вебхуков Invora")
    print(f"  слушает:          {args.host}:{args.port}")
    print(f"  URL для мерчанта: {url}")
    print(f"  секрет:           задан ({len(args.secret)} символов)")
    if args.fail_first:
        print(f"  первые {args.fail_first} запросов получат 500")
    print("\nЧтобы Invora могла доставлять сюда, в .env нужно:")
    print("  INVORA_WEBHOOK_ALLOW_LOCAL_TARGETS=true")
    print("\nОстановка — Ctrl+C.")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print(f"\nОстановлено. Принято запросов: {Handler.received}")
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
