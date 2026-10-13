"""Секреты: API-ключи, шифрование секретов мерчанта, подпись вебхуков.

Ключевые правила:
  * API-ключ показывается владельцу ровно один раз, в БД лежит только SHA-256;
  * webhook-секрет и xpub шифруются симметрично ключом из окружения;
  * подпись вебхука включает timestamp — иначе возможен replay.
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
import time
from dataclasses import dataclass

from cryptography.fernet import Fernet, InvalidToken

API_KEY_BYTES = 32
API_KEY_PREFIX_LEN = 16
SIGNATURE_VERSION = "v1"
SIGNATURE_TOLERANCE_SECONDS = 300


class SecurityError(Exception):
    """Нарушение криптографического инварианта."""


def hash_api_key(api_key: str) -> str:
    """SHA-256 от API-ключа.

    Argon2/bcrypt здесь не нужны: ключ — 256 бит случайности, а не пароль,
    а на каждом запросе платить за медленный KDF нельзя.
    """
    return hashlib.sha256(api_key.encode("utf-8")).hexdigest()


def key_prefix(api_key: str) -> str:
    """Публичный префикс ключа — для показа в UI и для поиска строки в БД."""
    return api_key[:API_KEY_PREFIX_LEN]


@dataclass(frozen=True, slots=True)
class IssuedApiKey:
    """Результат выпуска ключа: полный ключ отдаётся один раз и не хранится."""

    full_key: str
    prefix: str
    key_hash: str

    @classmethod
    def generate(cls, env: str = "live") -> IssuedApiKey:
        token = secrets.token_urlsafe(API_KEY_BYTES)
        full = f"inv_{env}_{token}"
        return cls(full_key=full, prefix=key_prefix(full), key_hash=hash_api_key(full))


def generate_webhook_secret() -> str:
    return secrets.token_urlsafe(32)


def constant_time_equals(left: str, right: str) -> bool:
    return hmac.compare_digest(left.encode("utf-8"), right.encode("utf-8"))


class SecretBox:
    """Симметричное шифрование секретов мерчанта (webhook_secret, xpub)."""

    def __init__(self, key: str) -> None:
        if not key:
            raise SecurityError("INVORA_SECRET_KEY не задан")
        try:
            self._fernet = Fernet(key.encode("utf-8"))
        except (ValueError, TypeError) as exc:
            raise SecurityError(
                "INVORA_SECRET_KEY не является валидным Fernet-ключом. "
                'Сгенерировать: python -c "from cryptography.fernet import Fernet; '
                'print(Fernet.generate_key().decode())"'
            ) from exc

    @staticmethod
    def generate_key() -> str:
        return Fernet.generate_key().decode("utf-8")

    def encrypt(self, plaintext: str) -> str:
        return self._fernet.encrypt(plaintext.encode("utf-8")).decode("utf-8")

    def decrypt(self, token: str) -> str:
        try:
            return self._fernet.decrypt(token.encode("utf-8")).decode("utf-8")
        except InvalidToken as exc:
            raise SecurityError(
                "не удалось расшифровать секрет: ключ не тот или данные повреждены"
            ) from exc


def sign_webhook(secret: str, raw_body: bytes, timestamp: int | None = None) -> str:
    """Заголовок подписи вебхука: `t=<unix>,v1=<hex>`.

    Подписывается `f"{t}.{body}"` — timestamp внутри подписи закрывает replay.
    Схема намеренно повторяет привычную разработчикам схему Stripe.
    """
    ts = int(time.time()) if timestamp is None else int(timestamp)
    mac = hmac.new(secret.encode("utf-8"), f"{ts}.".encode("utf-8") + raw_body, hashlib.sha256)
    return f"t={ts},{SIGNATURE_VERSION}={mac.hexdigest()}"


def parse_signature_header(header: str) -> tuple[int, str]:
    """Разобрать заголовок подписи. Бросает SecurityError при любой аномалии."""
    parts: dict[str, str] = {}
    for chunk in header.split(","):
        name, _, value = chunk.strip().partition("=")
        if name and value:
            parts[name] = value
    if "t" not in parts or SIGNATURE_VERSION not in parts:
        raise SecurityError("в заголовке подписи нет обязательных полей t и v1")
    try:
        ts = int(parts["t"])
    except ValueError as exc:
        raise SecurityError("timestamp в подписи не является целым числом") from exc
    return ts, parts[SIGNATURE_VERSION]


def verify_webhook(
    secret: str,
    raw_body: bytes,
    header: str,
    tolerance_seconds: int = SIGNATURE_TOLERANCE_SECONDS,
    now: int | None = None,
) -> bool:
    """Проверить подпись вебхука. Эталонная реализация — для SDK и для тестов."""
    try:
        ts, provided = parse_signature_header(header)
    except SecurityError:
        return False
    current = int(time.time()) if now is None else int(now)
    if abs(current - ts) > tolerance_seconds:
        return False
    expected = sign_webhook(secret, raw_body, ts)
    _, _, expected_mac = expected.partition(f"{SIGNATURE_VERSION}=")
    return constant_time_equals(provided, expected_mac)


def mask_secret(value: str, keep: int = 4) -> str:
    """Замаскировать секрет для логов."""
    if not value:
        return ""
    if len(value) <= keep:
        return "*" * len(value)
    return f"{value[:keep]}{'*' * (len(value) - keep)}"
