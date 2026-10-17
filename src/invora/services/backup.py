"""Резервная копия: дамп базы и шифрованный список переменных.

ЗАЧЕМ ЭТО ВООБЩЕ. Хостинг делает свои копии, но восстановление из них —
вопрос недель, а нам нужен ориентир «полдня». Значит копия должна быть
у нас: файл, который лежит у владельца и разворачивается на новом сервере
по инструкции, без обращения к хостингу.

ПОЧЕМУ JSON, А НЕ `pg_dump`. `pg_dump` может отсутствовать на хостинге, и это
выяснилось бы в самый неподходящий момент — при первой же попытке копии.
Дамп через SQLAlchemy работает на любой базе, которую мы поддерживаем, и его
же можно проверить на SQLite в тестах. Цена — восстановление скриптом, который
вставляет строки по одной; для базы в единицы мегабайт это секунды.

ПОЧЕМУ ОТДЕЛЬНО ШИФРУЕТСЯ СПИСОК ПЕРЕМЕННЫХ. В переменных лежат ключи
и токены; без них копия базы бесполезна — восстановить сервис, который не может
подписать вебхук, нельзя. Но класть их в архив открытым текстом нельзя тем
более. Поэтому они шифруются ПАРОЛЬНОЙ ФРАЗОЙ ВЛАДЕЛЬЦА, а не нашим
`SECRET_KEY`: при потере сервера теряется и `SECRET_KEY`, и зашифрованное им
стало бы мусором ровно в тот момент, когда нужно.
"""

from __future__ import annotations

import base64
import hashlib
import json
import logging
from typing import Any

from cryptography.fernet import Fernet, InvalidToken

logger = logging.getLogger(__name__)

#: Поля настроек, которые НЕ попадают в список переменных. Список короткий
#: и намеренно явный: всё, что не перечислено, считается нужным для
#: восстановления. Ошибка в обратную сторону (забыть нужное) дороже, чем
#: положить лишнее в зашифрованный файл.
SECRET_FIELDS: frozenset[str] = frozenset(
    {
        "database_url",
        "secret_key",
        "telegram_bot_token",
        "admin_telegram_ids",
        "tron_api_key",
        "trongrid_api_key",
        "ton_api_key",
        "bsc_rpc_urls",
        "solana_rpc_urls",
        "tron_rpc_urls",
        "public_base_url",
        "backup_passphrase",
    }
)


class BackupError(RuntimeError):
    """Копию нельзя собрать или прочитать."""


async def dump_tables(session_factory: Any) -> dict[str, list[dict[str, Any]]]:  # noqa: ANN401
    """Выгрузить все таблицы в словарь «имя → строки».

    Порядок таблиц берётся из метаданных, а не из алфавита: при восстановлении
    важно вставлять родителей раньше детей, иначе внешние ключи не дадут.
    Функция асинхронная, потому что весь доступ к базе в проекте такой:
    синхронный вызов здесь означал бы второй механизм работы с сессиями.
    """
    from sqlalchemy import select

    from invora.db.models import Base

    result: dict[str, list[dict[str, Any]]] = {}
    async with session_factory() as session:
        try:
            for table in Base.metadata.sorted_tables:
                rows = (await session.execute(select(table))).mappings().all()
                result[table.name] = [dict(row) for row in rows]
        except Exception as exc:  # noqa: BLE001 — причину увидит вызывающий
            raise BackupError(f"дамп не удался: {exc}") from exc
    return result


def render_dump(data: dict[str, list[dict[str, Any]]]) -> str:
    """Дамп в текст. Даты и Decimal сериализуются строкой, чтобы не терять
    точность и не зависеть от версии Python при чтении обратно."""
    return json.dumps(data, ensure_ascii=False, indent=1, default=str)


def env_document(settings: Any) -> dict[str, str]:  # noqa: ANN401
    """Список переменных окружения, нужных для восстановления.

    Берётся из настроек, а не из `os.environ`: в окружении хостинга лежит
    много служебного, и копировать его целиком значит тащить в архив чужие
    секреты. Значения приводятся к строкам — так они и живут в переменных.
    """
    document: dict[str, str] = {}
    # Поля берём у КЛАССА, а не у экземпляра: в pydantic 2.11 доступ через
    # экземпляр объявлен устаревшим, а в проекте предупреждения превращаются
    # в ошибки — тест поймал это сразу.
    for name in type(settings).model_fields:
        value = getattr(settings, name, None)
        if value is None or name not in SECRET_FIELDS:
            continue
        if isinstance(value, (str, bytes)):
            document[name] = str(value)
        elif isinstance(value, (list, tuple, set, frozenset)):
            document[name] = ",".join(str(item) for item in sorted(value, key=str))
        else:
            document[name] = str(value)
    return document


def _key(passphrase: str) -> bytes:
    """Ключ из парольной фразы.

    PBKDF2 с фиксированной солью: соль не секрет, её задача — не дать
    использовать готовые радужные таблицы. Итераций много намеренно: файл
    шифруется раз в сутки, а подбирать пароль будет дорого.
    """
    if not passphrase.strip():
        raise BackupError("пустая парольная фраза: шифровать нечем")
    digest = hashlib.pbkdf2_hmac(
        "sha256", passphrase.encode("utf-8"), b"invora-backup", 200_000
    )
    return base64.urlsafe_b64encode(digest)


def encrypt_env(document: dict[str, str], *, passphrase: str) -> str:
    """Зашифровать список переменных. Возвращает строку для файла."""
    payload = json.dumps(document, ensure_ascii=False).encode("utf-8")
    return Fernet(_key(passphrase)).encrypt(payload).decode("ascii")


def decrypt_env(token: str, *, passphrase: str) -> dict[str, str]:
    """Расшифровать список переменных. Неверная фраза — понятная ошибка."""
    try:
        raw = Fernet(_key(passphrase)).decrypt(token.encode("ascii"))
    except (InvalidToken, ValueError) as exc:
        raise BackupError(
            "не удалось расшифровать список переменных: "
            "неверная парольная фраза или файл повреждён"
        ) from exc
    return json.loads(raw.decode("utf-8"))
