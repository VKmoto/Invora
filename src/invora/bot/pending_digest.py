"""Утренняя сводка о заявках, которые ждут решения.

ЗАЧЕМ. Мгновенные уведомления о новой заявке уже есть, но их можно
пролистать, а заявка останется ждать — и владелец узнает об этом, только
зайдя в бот. Он описал поведение прямо: «я каждые полчаса захожу посмотреть,
не появились ли новые заявки». Опрос — не работа владельца, а работа бота:
раз в сутки он сам напомнит, сколько ждёт решения, и даст кнопку в очередь.

ПОЧЕМУ В ПРОЦЕССЕ БОТА, А НЕ В ВОРКЕРЕ. Сообщение несёт кнопку, а кнопки
умеет только бот: воркерская очередь хранит текст. Заодно это тот же
процесс, где живёт ежедневная копия (см. `services/backup.py`), — ровно
одно место, где живут задачи «раз в сутки».

ЧАС ПО МОСКВЕ. 10:00 — начало рабочего дня владельца; ночная сводка
бесполезна. Смещение фиксированное (+3), как у копии: в России нет перехода
на летнее время, и «10:00» должно означать одно и то же круглый год.

ПУСТАЯ ОЧЕРЕДЬ — МОЛЧАНИЕ. «Заявок нет» каждый день превратилось бы
в шум, который перестают читать, — а тогда пропустят и непустую.
"""

from __future__ import annotations

import asyncio
import logging

from invora.bot import admin_keyboards, admin_texts
from invora.services import admin as service_admin
from invora.services.alerts import message_owners
from invora.services.backup import seconds_until

logger = logging.getLogger(__name__)

#: Час сводки по Москве (UTC+3).
DIGEST_HOUR_MSK = 10


async def send_pending_digest(
    session_factory, bot, *, owner_ids, now=None  # noqa: ANN001, ANN003
) -> int:
    """Отправить владельцам сводку очереди. Возвращает число доставленных.

    Ноль — это не ошибка: очередь пуста (молчим) или получатели не настроены.
    """
    async with session_factory() as session:
        digest = await service_admin.pending_digest(session)
        if digest.total == 0:
            logger.info("сводка о заявках не отправлена: очередь пуста")
            return 0
        logger.info(
            "сводка о заявках: ждёт %s (заполненных %s, начатых %s)",
            digest.total,
            digest.submitted,
            digest.started,
        )
        return await message_owners(
            session,
            bot,
            owner_ids=owner_ids,
            build=lambda: (
                admin_texts.pending_digest_text(digest),
                admin_keyboards.pending_jump(),
            ),
        )


async def pending_digest_forever(session_factory, settings, bot) -> None:  # noqa: ANN001
    """Присылать сводку каждый день в назначенный час.

    Цикл не должен умирать от ошибки: иначе напоминаний не будет молча —
    до того дня, когда они понадобятся. Поэтому исключение остаётся
    в журнале, а цикл живёт дальше (та же логика, что у ежедневной копии).
    """
    while True:
        delay = seconds_until(DIGEST_HOUR_MSK)
        logger.info(
            "следующая сводка о заявках через %.0f с (в %02d:00 МСК)",
            delay,
            DIGEST_HOUR_MSK,
        )
        await asyncio.sleep(delay)
        try:
            await send_pending_digest(
                session_factory,
                bot,
                owner_ids=list(getattr(settings, "admin_telegram_ids", []) or []),
            )
        except Exception as exc:  # noqa: BLE001 — цикл обязан жить дальше
            logger.exception("сводка о заявках упала: %s", exc)
        # Минута, а не сутки: если часы сервера дёрнутся назад, цикл
        # не отправит сводку второй раз в ту же минуту.
        await asyncio.sleep(60)
