"""Точка входа Telegram-бота.

Бот работает длинным опросом (long polling), а не вебхуком: это не требует
публичного адреса и работает за NAT, что важно на дешёвом хостинге.

Запуск без ключа шифрования или токена бота запрещён: «полуработающий»
платёжный сервис опаснее неработающего — владелец думает, что всё настроено.
"""

from __future__ import annotations

import asyncio
import logging
import re

from aiogram import Bot, Dispatcher, Router
from aiogram.client.default import DefaultBotProperties
from aiogram.client.session.aiohttp import AiohttpSession
from aiogram.client.telegram import TelegramAPIServer
from aiogram.enums import ParseMode
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import ErrorEvent
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from invora.bot import keyboards, ui
from invora.bot.handlers import build_router
from invora.bot.pending_digest import pending_digest_forever
from invora.i18n import t as tr
from invora.bot.middlewares import (
    DbSessionMiddleware,
    LanguageMiddleware,
    MerchantMiddleware,
    UpdateLogMiddleware,
)
from invora.core.config import Settings, get_settings
from invora.core.heartbeat import beat_forever
from invora.services.backup import backup_forever
from invora.core.preflight import Level, collect_issues, errors
from invora.core.security import SecretBox
from invora.db.session import build_engine, build_session_factory, init_models

logger = logging.getLogger(__name__)


def build_dispatcher(
    settings: Settings,
    session_factory: async_sessionmaker[AsyncSession],
    secret_box: SecretBox,
    *,
    router: Router | None = None,
) -> Dispatcher:
    """Собрать диспетчер.

    `settings` и `secret_box` уходят в `workflow_data` — они одинаковы для
    всех апдейтов и не должны вычисляться в каждом обработчике.

    Роутер можно передать своим: `build_router()` включает МОДУЛЬНЫЕ роутеры,
    а один и тот же роутер aiogram запрещает включать в двух родителей. В бою
    диспетчер собирается один раз на процесс, поэтому там это не мешает;
    в проверках своя копия позволяет собрать диспетчер, не мешая другим.
    """
    dispatcher = Dispatcher(
        storage=MemoryStorage(),
        settings=settings,
        secret_box=secret_box,
    )
    # Порядок важен и проверен:
    # 1. журналирование — первым, чтобы записать начало работы даже если
    #    дальше всё встанет (см. `UpdateLogMiddleware`);
    # 2. язык — ДО мерчанта: текст отказа приостановленному мерчанту собирается
    #    в следующем middleware, и язык должен быть уже выбран;
    # 3. сессия базы — нужна всем последующим;
    # 4. мерчант — по нему определяется владелец и запоминается язык.
    dispatcher.update.outer_middleware(UpdateLogMiddleware())
    dispatcher.update.outer_middleware(LanguageMiddleware())
    dispatcher.update.outer_middleware(DbSessionMiddleware(session_factory))
    dispatcher.update.outer_middleware(MerchantMiddleware())
    dispatcher.include_router(router if router is not None else build_router())
    # Падение обработчика не должно выглядеть как «бот завис».
    dispatcher.errors.register(on_handler_error)
    return dispatcher


async def on_handler_error(event: ErrorEvent) -> None:
    """Обработчик упал: сказать об этом журналу и человеку.

    ЗАЧЕМ. Исключение в обработчике раньше означало ТИШИНУ в ответ: человек
    нажимает кнопку, ничего не происходит, и он не знает — ждать, нажимать
    ещё раз или писать владельцу. Снаружи это неотличимо от зависания,
    на которое уже жаловались. Теперь причина попадает в журнал целиком
    (её видно в панели хостинга), а человек получает короткое объяснение.
    """
    logger.error("обработчик упал: %r", event.exception, exc_info=event.exception)
    # Текст берётся из каталога: падение обработчика случается и у английского
    # мерчанта, а «внутренняя ошибка» на чужом языке читается как поломка.
    text = tr("error.internal")
    try:
        update = event.update
        callback = update.callback_query
        if callback is not None:
            await callback.answer(tr("alert.internal_error"), show_alert=True)
            if callback.message is not None:
                await ui.say(
                    callback.message, text, reply_markup=keyboards.back_to_menu()
                )
            return
        if update.message is not None:
            await ui.say(update.message, text, reply_markup=keyboards.back_to_menu())
    except Exception:  # noqa: BLE001 — объяснение не должно падать само
        logger.debug("не удалось объяснить сбой пользователю", exc_info=True)


def check_settings(settings: Settings) -> list[str]:
    """Ошибки конфигурации, при которых бот обязан не запуститься.

    Возвращает только ошибки: предупреждения не мешают работе и печатаются
    отдельно, чтобы не пугать владельца зря.
    """
    issues = errors(collect_issues(settings, needs_telegram=True))
    return [issue.message for issue in issues]


DEFAULT_API_BASE = "https://api.telegram.org"


def _redact_proxy(proxy: str) -> str:
    """Адрес прокси без учётных данных — для журнала.

    Прокси может быть с логином и паролем (`socks5://user:pass@host:port`),
    а журнал уходит и в `docker logs`, и в глаза тому, кто разбирает инцидент.
    Схема, хост и порт полезны; пароль — нет.
    """
    return re.sub(r"//[^@/]+@", "//***@", proxy)


def build_bot(settings: Settings) -> Bot:
    """Собрать бота, при необходимости через другой адрес Bot API или прокси.

    Настройка нужна там, где `api.telegram.org` недоступен напрямую: при
    разработке из России Telegram требует VPN, а локальный сервер Bot API или
    прокси позволяет обойтись без него. Тот же адрес использует уведомитель,
    поэтому настройка одна на все роли.

    Прокси и адрес — разные вещи, и одного адреса иногда мало: если провайдер
    не пропускает пакеты до api.telegram.org, подмена адреса ничего не меняет,
    а прокси меняет маршрут.
    """
    base = settings.telegram_api_base.strip().rstrip("/")
    proxy = (settings.telegram_proxy or "").strip() or None

    session = None
    if (base and base != DEFAULT_API_BASE) or proxy is not None:
        kwargs: dict[str, object] = {}
        if base and base != DEFAULT_API_BASE:
            # Локальный сервер Bot API умеет отдавать файлы по своим путям,
            # поэтому адрес передаётся целиком, а не только как хост.
            logger.info("используется Bot API по адресу %s", base)
            kwargs["api"] = TelegramAPIServer.from_base(base)
        if proxy is not None:
            logger.info("Telegram через прокси %s", _redact_proxy(proxy))
            kwargs["proxy"] = proxy
        session = AiohttpSession(**kwargs)

    return Bot(
        token=settings.telegram_bot_token,
        session=session,
        default=DefaultBotProperties(parse_mode=ParseMode.HTML),
    )


def describe_admins(settings: Settings) -> str:
    """Строка для журнала: кого бот считает владельцем сервиса.

    Пишется при каждом запуске, потому что это первый вопрос при разборе
    «пульт не открывается». Ответ на него должен быть в журнале, а не
    в догадках: список ID — не секрет, а настройка, и её видно владельцу.
    """
    admins = list(settings.admin_telegram_ids or [])
    if not admins:
        return "владельцев нет: пульт недоступен никому"
    return f"владельцев {len(admins)}: " + ", ".join(str(item) for item in admins)


#: Виды апдейтов, на которые бот ПОДПИСАН.
#:
#: Зачем ограничивать: без списка Telegram присылает всё, на что бот подписан
#: по умолчанию, — включая реакции, изменения членства и сообщения бизнес-чатов.
#: Обработчиков для них у нас нет, то есть каждый такой апдейт проходил цепочку
#: middleware и уходил в никуда, занимая очередь. В живом журнале это выглядело
#: как непрерывный поток «апдейт начат / обработан» без единого ответа, и понять
#: по нему, что происходит, было нельзя.
#:
#: Список обязан совпадать с тем, что мы действительно обрабатываем:
#: текстовые сообщения (в том числе `successful_payment` и команды), нажатия
#: кнопок и запрос подтверждения перед оплатой звёздами. Появится обработчик
#: нового вида — его надо добавить и сюда, иначе он просто не придёт.
ALLOWED_UPDATES = ["message", "callback_query", "pre_checkout_query"]


async def run(settings: Settings) -> None:
    engine = build_engine(settings.database_url)
    if settings.is_sqlite:
        # Локально схему удобно иметь сразу. В проде — только Alembic.
        await init_models(engine)
    session_factory = build_session_factory(engine)

    bot = build_bot(settings)
    dispatcher = build_dispatcher(settings, session_factory, SecretBox(settings.secret_key))

    # Признак жизни для супервизора: он перезапускает роль, которая перестала
    # отмечаться. Без этого зависший бот оставался жив для операционной системы
    # и не перезапускался никогда (проверено на живом использовании).
    beat = asyncio.create_task(beat_forever(), name="heartbeat")
    # Ежедневная резервная копия живёт В ПРОЦЕССЕ БОТА: архив отправляется
    # через бота, а второго экземпляра быть не может — Telegram отдаёт апдейты
    # только одному получателю.
    backup = asyncio.create_task(
        backup_forever(session_factory, settings, bot), name="backup"
    )
    # Утренняя сводка о заявках — рядом и по той же причине: у неё кнопка
    # «в очередь», а кнопки умеет только бот.
    digest = asyncio.create_task(
        pending_digest_forever(session_factory, settings, bot), name="pending-digest"
    )
    try:
        me = await bot.get_me()
        logger.info("бот @%s запущен (окружение %s)", me.username, settings.env)
        logger.info("админ-пульт: %s", describe_admins(settings))
        # Сбрасываем накопившиеся апдейты: старые кнопки после рестарта
        # всё равно не соответствуют текущему состоянию диалогов.
        await bot.delete_webhook(drop_pending_updates=True)
        await dispatcher.start_polling(bot, allowed_updates=ALLOWED_UPDATES)
    finally:
        beat.cancel()
        backup.cancel()
        digest.cancel()
        await bot.session.close()
        await engine.dispose()
        logger.info("бот остановлен")


def main() -> None:
    settings = get_settings()
    logging.basicConfig(
        level=getattr(logging, settings.log_level.upper(), logging.INFO),
        format="%(asctime)s %(levelname)-7s %(name)s: %(message)s",
    )

    problems = check_settings(settings)
    if problems:
        for problem in problems:
            logger.error("настройка не готова: %s", problem)
        raise SystemExit(2)

    for issue in collect_issues(settings, needs_telegram=True):
        if issue.level is Level.WARNING:
            logger.warning("%s", issue.message)

    try:
        asyncio.run(run(settings))
    except KeyboardInterrupt:
        logger.info("остановка по Ctrl+C")


if __name__ == "__main__":
    main()
