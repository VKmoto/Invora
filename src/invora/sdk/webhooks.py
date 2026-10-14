"""Эталонная проверка подписи вебхука — для бота мерчанта.

Файл намеренно не имеет **ни одного** внутреннего импорта: его можно
скопировать в свой проект целиком и не тянуть за собой сервис. Это тот же
принцип, что и у `invora/sdk/stars.py`, и он проверяется тестом.

Подпись устроена как у Stripe: `X-Invora-Signature: t=<unix>,v1=<hex>`, где
`v1 = HMAC-SHA256(secret, f"{t}.{raw_body}")`. Timestamp внутри подписи
закрывает повтор: перехваченный запрос нельзя отправить ещё раз через час.

Три вещи, на которых ошибаются чаще всего:

  * подписывается **сырое** тело запроса, а не пересобранный JSON. Разобрали
    тело в объект и сериализовали заново — подпись перестанет сходиться;
  * сравнивать нужно `compare_digest`, а не `==`: обычное сравнение строк
    раскрывает секрет по времени выполнения;
  * старый timestamp — это отказ, даже если подпись верна.
"""

from __future__ import annotations

import hashlib
import hmac
import time
from dataclasses import dataclass

#: Имя версии схемы подписи в заголовке.
SIGNATURE_VERSION = "v1"
#: Сколько секунд подпись считается свежей.
DEFAULT_TOLERANCE_SECONDS = 300


class SignatureError(Exception):
    """Заголовок подписи разобрать не удалось."""


@dataclass(frozen=True, slots=True)
class ParsedSignature:
    timestamp: int
    mac: str


def parse_signature_header(header: str) -> ParsedSignature:
    """Разобрать заголовок подписи.

    Бросает `SignatureError` с понятной причиной: молча вернуть «не совпало»
    значит усложнить отладку у мерчанта.
    """
    if not header:
        raise SignatureError("заголовок подписи отсутствует")

    parts: dict[str, str] = {}
    for chunk in header.split(","):
        name, _, value = chunk.strip().partition("=")
        if name and value:
            parts[name] = value

    if "t" not in parts:
        raise SignatureError("в заголовке нет поля t")
    if SIGNATURE_VERSION not in parts:
        raise SignatureError(f"в заголовке нет поля {SIGNATURE_VERSION}")

    try:
        timestamp = int(parts["t"])
    except ValueError as exc:
        raise SignatureError(f"t не является целым числом: {parts['t']!r}") from exc

    return ParsedSignature(timestamp=timestamp, mac=parts[SIGNATURE_VERSION])


def compute_signature(secret: str, raw_body: bytes, timestamp: int) -> str:
    """Посчитать значение `v1` для тела и метки времени."""
    mac = hmac.new(
        secret.encode("utf-8"),
        f"{int(timestamp)}.".encode("utf-8") + raw_body,
        hashlib.sha256,
    )
    return mac.hexdigest()


def verify_signature(
    secret: str,
    raw_body: bytes,
    header: str,
    *,
    tolerance_seconds: int = DEFAULT_TOLERANCE_SECONDS,
    now: int | None = None,
) -> bool:
    """Проверить подпись. `True` — запрос можно обрабатывать.

    `now` и `tolerance_seconds` параметризованы, чтобы это же поведение
    проверялось тестами без ожидания реального времени.
    """
    try:
        parsed = parse_signature_header(header)
    except SignatureError:
        return False

    current = int(time.time()) if now is None else int(now)
    if abs(current - parsed.timestamp) > tolerance_seconds:
        return False

    expected = compute_signature(secret, raw_body, parsed.timestamp)
    return hmac.compare_digest(expected, parsed.mac)
