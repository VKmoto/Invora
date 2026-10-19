"""Тревоги владельцу сервиса.

ЗАЧЕМ. Всё, что мы пишем в журнал как ошибку, видит только тот, кто этот
журнал читает. На практике это значит «никто»: пока не позовут или пока
не заглянут. А самые дорогие отказы у нас тихие — отставание чтения цепи
(платежи не находятся, снаружи всё выглядит работающим), подтягивание
курсора (часть истории пропущена), откат блока (товар выдан, денег нет),
окончательно проваленная доставка (продавец перестал получать уведомления).
Общее у них одно: узнать о них от клиента дороже, чем от собственного бота.

УСТРОЙСТВО. Тревога — это обычное сообщение в очереди уведомлений, только
адресованное мерчанту владельца. Поэтому она переживает перезапуск
процесса, повторяется при сбое доставки, попадёт в статистику очереди
и придёт в тот же чат с ботом. Второй механизм доставки не нужен: он бы
разошёлся с первым, и однажды мы бы «не получили тревогу» именно потому,
что она ходила другим путём.

КЛЮЧ ИДЕМПОТЕНТНОСТИ ОБЯЗАТЕЛЕН, и это не формальность. Тревога ставится
из фонового цикла, то есть проверку проходит каждые 15–60 секунд. Без ключа
владелец получал бы одну и ту же тревогу десятки раз в час и перестал бы
их читать — а это ровно то, от чего мы уходим. Ключ должен описывать
СОБЫТИЕ, а не момент времени (например, «курсор подтянут до блока 12345»),
тогда повторная постановка того же события ничего не добавит.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping, Sequence

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from invora.core.config import Settings
from invora.db.models import Merchant
from invora.i18n import DEFAULT_LANGUAGE, language, t
from invora.services.notifications import notify

logger = logging.getLogger(__name__)

#: Вид уведомления для тревог. Отдельно от прочих: владелец должен видеть,
#: что это тревога сервиса, а не сообщение о его собственных платежах.
ALERT_KIND = "service_alert"


async def message_owners(
    session: AsyncSession,
    bot: object,
    *,
    owner_ids: Sequence[int],
    build: Callable[[], tuple[str, object]],
) -> int:
    """Написать владельцам напрямую — каждому на его языке.

    ЧЕМ ОТЛИЧАЕТСЯ ОТ `alert_owners`. Тот ставит сообщение в очередь: это
    правильно для тревог, которые рождаются в фоне и обязаны пережить
    перезапуск. Здесь сообщение несёт КНОПКУ («открыть очередь заявок»),
    а очередь хранит только текст — поэтому отправка прямая.

    ЯЗЫК БЕРЁТСЯ У ПОЛУЧАТЕЛЯ, а не у того, кто действие совершил: владельцев
    может быть несколько, и у каждого свой язык. `build` вызывается внутри
    языка получателя и возвращает текст и разметку — собрать их один раз
    значило бы отдать второму владельцу язык первого (та же ошибка уже
    разбиралась в тревогах сервиса).

    Ошибка отправки одному получателю не мешает остальным и не отменяет
    действие: она остаётся строкой в журнале.

    ЧТО ИМЕННО ОТПРАВЛЯТЬ, решает `build`: строку — обычным сообщением,
    rich-сообщение из блоков — методом `sendRichMessage`. Сервис не знает,
    что такое блоки, и не должен: он лишь различает «строка или нет».
    """
    ids = list(owner_ids)
    if not ids or bot is None:
        logger.warning("сообщение владельцам не отправлено: получатели не настроены")
        return 0

    rows = (
        await session.execute(select(Merchant).where(Merchant.telegram_id.in_(ids)))
    ).scalars()
    languages = {
        owner.telegram_id: owner.language for owner in rows if owner.language
    }

    delivered = 0
    for owner_id in ids:
        with language(languages.get(owner_id) or DEFAULT_LANGUAGE):
            payload, markup = build()
        try:
            if isinstance(payload, str):
                await bot.send_message(owner_id, payload, reply_markup=markup)  # type: ignore[attr-defined]
            else:
                await bot.send_rich_message(  # type: ignore[attr-defined]
                    chat_id=owner_id, rich_message=payload, reply_markup=markup
                )
        except Exception as exc:  # noqa: BLE001 — решение уже принято
            logger.warning("сообщение владельцу %s не доставлено: %s", owner_id, exc)
            continue
        delivered += 1
    return delivered


async def alert_owners(
    session: AsyncSession,
    *,
    settings: Settings,
    key: str,
    values: Mapping[str, object] | None = None,
    dedup_key: str,
) -> int:
    """Поставить тревогу всем владельцам сервиса.

    Возвращает число поставленных сообщений. Ноль — это не ошибка: владелец
    мог ещё не написать боту (тогда мерчанта нет), или такая тревога уже
    стоит в очереди. И то, и другое нормально, поэтому повода падать нет.

    Мерчанты НЕ создаются: заводить запись человеку, который боту не писал,
    значит придумывать ему чат, в который мы не сможем доставить. Тревога
    без получателя бессмысленна, а её появление в базе — враньё.

    ТЕКСТ СОБИРАЕТСЯ НА КАЖДОГО ПОЛУЧАТЕЛЯ, а не один на всех. Владельцев
    может быть несколько, и язык у них разный: готовая строка, собранная
    один раз, была бы на языке того, кто её собрал. Поэтому сюда приходит
    КЛЮЧ каталога и подстановки, а не готовый текст.

    Язык берётся из того, что запомнено у владельца, а при неизвестном —
    русский: тревога адресована оператору сервиса, а журналы сервиса
    по-русски, то есть это его рабочий язык.
    """
    owners = list(settings.admin_telegram_ids or [])
    if not owners:
        logger.debug("тревога не отправлена: владельцы не настроены")
        return 0

    result = await session.execute(
        select(Merchant).where(Merchant.telegram_id.in_(owners))
    )
    placed = 0
    for merchant in result.scalars():
        with language(merchant.language or DEFAULT_LANGUAGE):
            text = t(key, **(values or {}))
        notification = await notify(
            session,
            merchant=merchant,
            kind=ALERT_KIND,
            text=text,
            dedup_key=dedup_key,
        )
        if notification is not None:
            placed += 1

    if placed:
        # В журнал — по-русски: журнал читает владелец, и он на русском
        # независимо от того, на каком языке ушла тревога.
        with language(DEFAULT_LANGUAGE):
            logger.warning("тревога владельцу: %s", t(key, **(values or {})))
    return placed


async def alert_owners_from_env(
    session: AsyncSession,
    *,
    key: str,
    values: Mapping[str, object] | None = None,
    dedup_key: str,
) -> int:
    """Тревога владельцам с настройками из окружения.

    Нужна там, где объект настроек брать неоткуда: воркеры получают только
    те числа, которые им нужны для работы, и тащить в них весь Settings
    ради одной тревоги — лишняя связь. Настройки кэшированы, поэтому
    окружение на каждой тревоге не перечитывается.
    """
    from invora.core.config import get_settings

    return await alert_owners(
        session,
        settings=get_settings(),
        key=key,
        values=values,
        dedup_key=dedup_key,
    )
