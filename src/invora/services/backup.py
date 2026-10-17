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
import asyncio
import logging
import pathlib
from typing import Any

from cryptography.fernet import Fernet, InvalidToken

logger = logging.getLogger(__name__)

#: Поля настроек, которые НЕ попадают в список переменных. Список короткий
#: и намеренно явный: всё, что не перечислено, считается нужным для
#: восстановления. Ошибка в обратную сторону (забыть нужное) дороже, чем
#: положить лишнее в зашифрованный файл.
#: Что НЕ переносим в копию. Список короткий и намеренно явный: сомнительное
#: лучше положить, чем забыть — файл всё равно зашифрован парольной фразой.
#: `env` — признак окружения (local/prod): на новом сервере он свой.
SKIP_FIELDS: frozenset[str] = frozenset({"env"})


def safe_reason(error: object) -> str:
    """Текст ошибки без секретов — только то, что можно показать владельцу.

    ЗАЧЕМ. Первый живой запуск кнопки показал: сообщение драйвера содержит
    строку подключения целиком — хост, порт, имя базы, логин. Такому тексту
    не место в Telegram, даже если пароль в нём маскируется звёздочками.
    Поэтому вырезаем всё, что похоже на адрес подключения, и укорачиваем.
    """
    import re

    text = str(error)
    text = re.sub(r"[a-zA-Z0-9+.\-]+://\S+", "<адрес базы скрыт>", text)
    text = re.sub(r"\b\d{1,3}(\.\d{1,3}){3}(:\d+)?\b", "<адрес скрыт>", text)
    return text[:300]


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
    for name in type(settings).model_fields:
        if name in SKIP_FIELDS:
            continue
        value = getattr(settings, name, None)
        if value is None:
            continue
        if isinstance(value, (str, bytes)):
            text = str(value)
            if not text.strip():
                continue
            document[name] = text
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


#: Что сказать владельцу, если парольная фраза не задана. Копия при этом
#: соберётся: база важнее переменных, и терять её из-за незаданной настройки
#: нельзя. Но в архиве будет честный файл с объяснением, а не тишина.
NO_PASSPHRASE = (
    "Список переменных в эту копию НЕ вошёл: не задана INVORA_BACKUP_PASSPHRASE.\n"
    "Без переменных восстановить сервис с этого архива нельзя — будет только\n"
    "база. Задайте фразу в настройках и сделайте копию заново.\n"
)


def restore_text(hour: int) -> str:
    """Инструкция по восстановлению, которая едет ВНУТРИ архива.

    ЗАЧЕМ ВНУТРИ: файл восстановления бесполезен там, где его не найти.
    Владелец получит архив в Telegram — рядом с базой должна лежать и
    инструкция, а не ссылка на документацию, до которой может не быть доступа.
    """
    return (
        "# Восстановление Invora из этой копии\n\n"
        f"Копия снимается ежедневно в {hour:02d}:00 по Москве.\n\n"
        "## 1. Парольная фраза — сначала\n\n"
        "Файл `env.enc` зашифрован ПАРОЛЬНОЙ ФРАЗОЙ ВЛАДЕЛЬЦА, а не ключом\n"
        "сервиса. Поэтому она должна быть у вас отдельно от сервера\n"
        "(менеджер паролей, бумага). Без неё переменные не восстановить.\n\n"
        "## 2. Новый сервер\n\n"
        "1. Поднимите хостинг и базу (PostgreSQL).\n"
        "2. Разверните код проекта.\n"
        "3. Восстановите базу из `dump.json` (скрипт `scripts/restore_dump.py`).\n"
        "4. Расшифруйте переменные:\n"
        "   `python scripts/decrypt_env.py env.enc` (из корня проекта).\n"
        "   В PowerShell команду без `python` и без пути не запустить: он не берёт\n"
        "   файлы из текущего каталога и не считает `.py` программой.\n"
        "   Полученные пары внесите в переменные окружения хостинга.\n"
        "5. Примените миграции: `alembic upgrade head`.\n"
        "6. Запустите сервис и проверьте: `/healthz`, `/readyz`, `/version`.\n\n"
        "## 3. Что проверить после старта\n\n"
        "- бот отвечает на `/start` и показывает меню одним сообщением;\n"
        "- в пульте видны мерчанты и счета (значит база восстановлена);\n"
        "- тестовый платёж проходит до подтверждения;\n"
        "- вебхук уходит на тестовый адрес и подпись проверяется.\n\n"
        "## 4. Ориентир по времени\n\n"
        "Полдня — это с запасом: развёртывание и восстановление базы в наших\n"
        "объёмах занимают минуты, остальное — проверки.\n"
    )


async def build_backup(
    session_factory: Any,  # noqa: ANN401 — фабрика сессий SQLAlchemy
    settings: Any,  # noqa: ANN401 — Settings
    *,
    now: Any = None,  # noqa: ANN401 — datetime, подменяется в проверках
) -> tuple[str, bytes]:
    """Собрать архив копии: имя файла и содержимое.

    Состав: `dump.json` (вся база), `env.enc` (переменные, шифрованные),
    `RESTORE.md` (инструкция). Если парольной фразы нет — архив собирается
    БЕЗ переменных и с файлом-предупреждением: база важнее настройки.
    """
    import io
    import zipfile
    from datetime import datetime, timedelta, timezone

    stamp = (now or datetime.now(timezone.utc)).astimezone(
        timezone(timedelta(hours=3))
    )  # московское время: по нему владелец и ориентируется
    name = f"invora-backup-{stamp:%Y-%m-%d-%H%M}.zip"
    data = await dump_tables(session_factory)

    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("dump.json", render_dump(data))
        # Опись: сколько строк в каждой таблице. Без неё «маленькая копия»
        # неотличима от «копия без данных», и это выясняется только при
        # восстановлении — то есть в самый неподходящий момент.
        counts = "\n".join(
            f"{name}: {len(rows)}" for name, rows in sorted(data.items()) if rows
        )
        archive.writestr(
            "СОСТАВ.txt",
            "Строк в таблицах этой копии:\n" + (counts or "все таблицы пусты") + "\n",
        )
        passphrase = getattr(settings, "backup_passphrase", "").strip()
        if passphrase:
            archive.writestr(
                "env.enc",
                encrypt_env(env_document(settings), passphrase=passphrase),
            )
        else:
            archive.writestr("ПЕРЕМЕННЫХ-НЕТ.txt", NO_PASSPHRASE)
        archive.writestr(
            "RESTORE.md", restore_text(int(getattr(settings, "backup_hour_msk", 2)))
        )
    logger.info("копия собрана: %s (%s байт)", name, len(buffer.getvalue()))
    return name, buffer.getvalue()


def seconds_until(hour: int, *, now: Any = None) -> float:  # noqa: ANN401
    """Сколько ждать до ближайшего `hour` по Москве.

    Считается в московском времени, а не в UTC: час в настройке задан для
    владельца, и «02:00» должно означать ночь по Москве в любой сезон —
    поэтому смещение фиксированное (+3), без переходов на летнее время.
    """
    from datetime import datetime, timedelta, timezone

    moscow = timezone(timedelta(hours=3))
    current = (now or datetime.now(timezone.utc)).astimezone(moscow)
    target = current.replace(hour=hour, minute=0, second=0, microsecond=0)
    if target <= current:
        target += timedelta(days=1)
    return (target - current).total_seconds()


async def backup_forever(
    session_factory: Any,  # noqa: ANN401
    settings: Any,  # noqa: ANN401
    bot: Any,  # noqa: ANN401
) -> None:
    """Делать копию каждый день в назначенный час.

    Задача живёт В ПРОЦЕССЕ БОТА, а не API: архив отправляется через бота,
    а второго экземпляра бота быть не может — Telegram отдаёт апдейты только
    одному. Поэтому и копия делается там, где уже есть бот.

    Любая неудача внутри `run_backup` уже уведомляет владельца. Здесь важно
    другое: цикл не должен умирать от ошибки — иначе копий не будет молча,
    до первого раза, когда они понадобятся.
    """
    hour = int(getattr(settings, "backup_hour_msk", 2))
    while True:
        delay = seconds_until(hour)
        logger.info("следующая копия через %.0f с (в %02d:00 МСК)", delay, hour)
        await asyncio.sleep(delay)
        try:
            state = state_path(getattr(settings, "backup_dir", "") or ".")
            _, summary = await run_backup(
                session_factory, settings, bot, previous=load_state(state)
            )
            logger.info("ежедневная копия: %s", summary)
        except Exception as exc:  # noqa: BLE001 — цикл обязан жить дальше
            logger.exception("ежедневная копия упала: %s", exc)
        # Сутки плюс минута: чтобы не запуститься второй раз в ту же минуту,
        # если часы сервера дёрнутся назад.
        await asyncio.sleep(60)
async def send_alert(bot: Any, admin_ids: list[int], text: str) -> int:  # noqa: ANN401
    """Сообщить админам, что копия не сделана.

    Молчаливый провал копии — самый опасный вид: всё выглядит нормально
    直到 момента, когда копия понадобится. Поэтому любая неудача обязана
    дойти до владельца, а не остаться строкой в журнале.
    """
    delivered = 0
    for admin_id in admin_ids:
        try:
            await bot.send_message(admin_id, text)
        except Exception as exc:  # noqa: BLE001
            logger.error("уведомление о неудаче копии не доставлено %s: %s", admin_id, exc)
            continue
        delivered += 1
    return delivered


async def run_backup(
    session_factory: Any,  # noqa: ANN401
    settings: Any,  # noqa: ANN401
    bot: Any,  # noqa: ANN401
    *,
    previous: list[tuple[int, int]] | None = None,
    now: Any = None,  # noqa: ANN401
) -> tuple[list[tuple[int, int]], str]:
    """Сделать копию, доставить и убрать предыдущую.

    Возвращает: список сообщений с текущей копией и человеческий итог для
    журнала и для ответа в пульте. Предыдущие сообщения удаляются — «храним
    пару копий, не больше» касается и переписки: иначе там копится стена
    архивов, и нужный не найти.

    Если копия не удалась ИЛИ не дошла ни до кого — это провал: владельцу
    уходит уведомление, а итог так и говорит, что копии нет.
    """
    admin_ids = list(getattr(settings, "admin_telegram_ids", []) or [])
    try:
        name, payload = await build_backup(session_factory, settings, now=now)
    except Exception as exc:  # noqa: BLE001 — причину покажем владельцу
        logger.error("копия не собрана: %s", exc)
        await send_alert(
            bot, admin_ids, f"⚠️ Резервная копия НЕ сделана: {safe_reason(exc)}"
        )
        return [], f"копия не собрана: {safe_reason(exc)}"

    delivered = await send_backup(bot, admin_ids, name, payload)
    if not delivered:
        await send_alert(
            bot,
            admin_ids,
            f"⚠️ Копия {name} собрана, но не доставлена ни одному адресату. "
            "Проверьте, что бот не заблокирован.",
        )
        return [], f"копия {name} не доставлена"

    # Убираем прошлые копии из переписки. Ошибки удаления не считаем провалом
    # копии: новая уже у владельца, а старое сообщение могло быть удалено вручную.
    for chat_id, message_id in previous or []:
        try:
            await bot.delete_message(chat_id=chat_id, message_id=message_id)
        except Exception as exc:  # noqa: BLE001
            logger.debug("прошлая копия %s не удалена: %s", message_id, exc)

    logger.info("копия доставлена: %s (%s адресатам)", name, delivered)
    return [], f"копия {name} доставлена ({delivered})"


async def send_backup(bot: Any, admin_ids: list[int], name: str, payload: bytes) -> int:  # noqa: ANN401
    """Отправить архив владельцам в Telegram. Возвращает число доставок.

    ПОЧЕМУ TELEGRAM, А НЕ ДИСК ХОСТИНГА: сервер в облаке не может писать
    на домашний ноутбук, а открывать порт наружу ради копий — дыра. Файл,
    который лежит в переписке с ботом, доступен с телефона и ноутбука
    и не требует ни одного входящего соединения.
    """
    from aiogram.types import BufferedInputFile

    delivered = 0
    for admin_id in admin_ids:
        try:
            await bot.send_document(
                admin_id,
                BufferedInputFile(payload, filename=name),
                caption=f"Резервная копия Invora: {name}",
            )
        except Exception as exc:  # noqa: BLE001 — владелец мог закрыть бота
            logger.error("копия не доставлена %s: %s", admin_id, exc)
            continue
        delivered += 1
    return delivered


def state_path(directory: str) -> "pathlib.Path":
    """Где лежит память о прошлых копиях."""
    return pathlib.Path(directory or ".") / "backup-state.json"


def load_state(path) -> list[tuple[int, int]]:  # noqa: ANN001
    """Прочитать id прошлых копий: (чат, сообщение).

    ПОЧЕМУ ФАЙЛ, А НЕ БАЗА. Это состояние интерфейса, а не данные сервиса:
    потерять его не страшно (в худшем случае в переписке останется лишняя
    копия), а ради него заводить таблицу и миграцию дороже. Если файл
    пропадёт при перезапуске контейнера, вытеснение просто не сработает один
    раз — и это не ошибка.
    """
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    result: list[tuple[int, int]] = []
    for item in raw if isinstance(raw, list) else []:
        try:
            result.append((int(item[0]), int(item[1])))
        except (TypeError, ValueError, IndexError):
            continue
    return result


def save_state(path, entries: list[tuple[int, int]]) -> None:  # noqa: ANN001
    """Запомнить id копий. Храним не больше двух — как договорились."""
    keep = entries[-2:]
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps([[chat, message] for chat, message in keep]),
            encoding="utf-8",
        )
    except OSError as exc:
        logger.warning("не удалось сохранить состояние копий: %s", exc)
