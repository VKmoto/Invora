"""Помощники отправки сообщений: экран, служебная реплика и уборка за собой.

ДВА ВИДА СООБЩЕНИЙ, и разница между ними — не косметика.

**Экран** — то, по чему ходят кнопками. Он один на диалог и правится на месте
(`safe_edit`), поэтому лента меню не растёт, сколько бы раз вы ни нажали
«назад».

**Служебная реплика** — результат действия: «кошелёк добавлен», «ключ выпущен»,
«не удалось». Её смысл исчерпывается следующим нажатием. Такие реплики
запоминаются по одной на чат и удаляются, как только начинается следующее
действие. Иначе в переписке копится стена устаревших подтверждений, в которой
невозможно найти актуальное состояние.

**Конец сценария** с вводом текста — отдельный случай: приглашение «пришлите
адрес/номер/URL» было экраном, и после успеха его нужно УБРАТЬ, иначе оно
остаётся висеть рядом с итогом и предлагает уже сделанное. Для этого есть
`finish_scenario`: он убирает экран и отправляет итог репликой.

Отдельно убираются сообщения САМОГО человека, если они были частью сценария:
введённый адрес кошелька или URL вебхука больше не нужны после того, как их
приняли, а в переписке остаются навсегда. В личном чате бот вправе удалять
входящие (Telegram разрешает это именно для приватных чатов), и мы этим
пользуемся. Сообщения вне сценария не трогаем: человек может просто писать
боту, и удалять его слова было бы хамством.
"""

from __future__ import annotations

import logging

from aiogram import Bot
from aiogram.exceptions import TelegramBadRequest
from aiogram.types import CallbackQuery, InlineKeyboardMarkup, Message

from invora.bot import rich, texts

logger = logging.getLogger(__name__)

#: Telegram ограничивает текст всплывающего ответа 200 символами.
ALERT_LIMIT = 190

#: Содержимое экрана: обычный текст либо rich-сообщение из блоков.
Screen = str | rich.RichContent

#: Номер последней служебной реплики по каждому чату.
#:
#: В памяти процесса, а не в базе: это состояние интерфейса, а не данные
#: сервиса. На Amvera процесс один, поэтому словарь не расходится с реальностью;
#: после перезапуска в худшем случае останется одна лишняя реплика.
_transient: dict[int, int] = {}

#: Номер текущего экрана по каждому чату.
#:
#: Нужен командам: `/start`, отправленный второй раз, должен ПРАВИТЬ то же
#: сообщение, а не добавлять второе меню. Без этого переписка с ботом
#: превращается в стопку одинаковых меню, и в ней теряется актуальное.
_screen: dict[int, int] = {}

#: Вид текущего экрана: `text` или `rich`.
#:
#: Нужен потому, что rich-сообщение правится другим способом, чем обычное.
#: Без памяти каждый переход между видами стоил бы лишнего запроса: правка
#: заведомо чужого вида отклоняется, и только потом показывается новое.
_screen_kind: dict[int, str] = {}


def reset_transient_tracking() -> None:
    """Забыть все запомненные реплики и экраны. Нужно тестам и перезапуску."""
    _transient.clear()
    _screen.clear()
    _screen_kind.clear()


def remember_transient(chat_id: int, message_id: int) -> None:
    _transient[chat_id] = message_id


def known_transient(chat_id: int) -> int | None:
    return _transient.get(chat_id)


def remember_screen(chat_id: int, message_id: int, *, kind: str = rich.KIND_TEXT) -> None:
    _screen[chat_id] = message_id
    _screen_kind[chat_id] = kind


def known_screen(chat_id: int) -> int | None:
    return _screen.get(chat_id)


def known_screen_kind(chat_id: int) -> str:
    """Вид текущего экрана; неизвестен — считаем обычным текстом."""
    return _screen_kind.get(chat_id, rich.KIND_TEXT)


async def drop_screen(bot: Bot, chat_id: int, keep: int | None = None) -> None:
    """Удалить прошлый экран, если экраном стало другое сообщение.

    Зачем это нужно — видно на живом случае. Человек проходит сценарий
    добавления кошелька: бот правит свой экран на каждом шаге, а последний
    шаг («кошелёк добавлен») приходит ОТДЕЛЬНОЙ репликой с кнопкой «В меню».
    Нажатие по этой кнопке делало экраном реплику, а прежний экран — тот,
    где бот просил адрес, — оставался в переписке навсегда. Так в чате
    накапливались одинаковые панели, и в них терялось актуальное состояние.

    Инвариант простой: **экран в переписке один**. Если экраном становится
    другое сообщение, прошлое убирается.
    """
    message_id = _screen.get(chat_id)
    if message_id is None or message_id == keep:
        return
    _screen.pop(chat_id, None)
    _screen_kind.pop(chat_id, None)
    try:
        await bot.delete_message(chat_id, message_id)
    except Exception as exc:  # noqa: BLE001 — уборка не должна ломать сценарий
        logger.debug("прошлый экран %s не удалён: %s", message_id, exc)


async def _send_screen(
    bot: Bot,
    chat_id: int,
    content: Screen,
    reply_markup: InlineKeyboardMarkup | None,
    *,
    message: Message | None = None,
) -> Message:
    """Отправить экран: богатое сообщение — своим методом, текст — ответом.

    Rich-сообщение отправляется методом бота (`sendRichMessage`), а не
    ответом на сообщение: у `Message.answer` такого способа нет. Ответом
    отправляем текст — так сохраняется и цитирование в личном чате, и
    привычная проверкам запись «бот ответил».
    """
    if rich.kind_of(content) == rich.KIND_RICH:
        return await bot.send_rich_message(
            chat_id=chat_id,
            rich_message=content,  # type: ignore[arg-type]
            reply_markup=reply_markup,
        )
    if message is not None:
        return await message.answer(content, reply_markup=reply_markup)
    return await bot.send_message(chat_id, content, reply_markup=reply_markup)


async def _edit_screen(
    message: Message, content: Screen, reply_markup: InlineKeyboardMarkup | None
) -> None:
    """Изменить экран на месте — тем способом, который подходит его виду."""
    if rich.kind_of(content) == rich.KIND_RICH:
        await message.bot.edit_message_text(
            chat_id=message.chat.id,
            message_id=message.message_id,
            rich_message=content,  # type: ignore[arg-type]
            reply_markup=reply_markup,
        )
        return
    await message.edit_text(content, reply_markup=reply_markup)


async def show_screen(
    message: Message, content: Screen, reply_markup: InlineKeyboardMarkup | None = None
) -> None:
    """Показать экран по команде: правит прошлый экран, иначе отправляет новый.

    Так повторный `/start` не оставляет за собой второе меню: в переписке
    всегда ровно один экран, по которому и ходят кнопками.

    ВИД ЭКРАНА ВАЖЕН. Rich-сообщение правится другим способом, а экран
    другого вида править нельзя вовсе — поэтому вид хранится рядом с номером
    (`known_screen_kind`). Не совпал вид — не тратим заведомо неудачный
    запрос, а сразу показываем новый экран и убираем прежний.
    """
    bot = message.bot
    chat_id = message.chat.id
    kind = rich.kind_of(content)
    await drop_transient(bot, chat_id)

    # Прежний экран запоминаем ДО всего остального: после отправки нового
    # номера в памяти уже не будет, а убрать его надо именно по старому.
    previous = _screen.get(chat_id)
    if previous is not None and known_screen_kind(chat_id) == kind:
        try:
            await bot.edit_message_text(
                chat_id=chat_id,
                message_id=previous,
                **(
                    {"rich_message": content}
                    if kind == rich.KIND_RICH
                    else {"text": content}
                ),
                reply_markup=reply_markup,
            )
            return
        except TelegramBadRequest as exc:
            if "message is not modified" in str(exc):
                return
            # Экран мог быть удалён вручную — тогда просто отправим новый.
            # Прежний при этом убираем: если правка не удалась по другой причине
            # (например, сообщение слишком старое), он остался бы висеть вторым
            # меню, а это ровно та стопка, от которой мы уходим.
            logger.info(
                "экран не отредактировать (%s) — отправляю новым сообщением",
                str(exc)[:80],
            )

    # Номер нажатого сообщения фиксируем ДО отправки нового: убирать надо
    # именно его, а после отправки объект сообщения уже не наш ориентир.
    pressed_id = message.message_id
    sent = await _send_screen(
        bot, chat_id, content, reply_markup, message=message
    )
    remember_screen(chat_id, sent.message_id, kind=kind)
    # ЭКРАН ОДИН, и это не пожелание, а инвариант. Сюда попадают в трёх
    # случаях: экрана не было, править его нельзя (старое, удалённое) или
    # сменился ВИД (rich против обычного) — тогда старый экран остаётся
    # в чате вторым меню. Именно так у владельца появлялось «второе
    # начальное меню, идентичное первому», после чего начинался разбор
    # «бот не отвечает». Убираем прежний: сначала показали новое, потом
    # убрали старое — при сбое удаления человек увидит хотя бы новое меню.
    for message_id in (previous, pressed_id):
        if message_id is None or message_id == sent.message_id:
            continue
        await _delete_quietly(bot, chat_id, message_id)


async def restart_screen(
    bot: Bot, chat_id: int, content: Screen, reply_markup: InlineKeyboardMarkup | None = None
) -> Message | None:
    """Показать экран БЕЗУСЛОВНО: новый отправить, прежний убрать.

    ЗАЧЕМ ОТДЕЛЬНО ОТ `show_screen`. Тот сначала пытается ПРАВИТЬ прошлый
    экран, и на этом пути есть исходы, в которых человек не видит ничего:
    правка отклонена как «текст не изменился», прежний экран удалён вручную,
    сообщение слишком старое. Для кнопочных переходов это приемлемо — экран
    уже есть, он просто не меняется. Для `/start` неприемлемо: человек нажал
    «Начать» и обязан увидеть меню, даже если в памяти остался номер давно
    удалённого сообщения. Поэтому команда не правит ничего: она отправляет
    новый экран и убирает прежний.

    ПОРЯДОК: СНАЧАЛА НОВОЕ, ПОТОМ УБОРКА. Обратный порядок давал ровно то,
    на что пожаловался владелец: на полсекунды чат пустел — в нём оставался
    только «/start», — и лишь потом появлялось меню. Между удалением
    и отправкой всегда есть сетевой зазор, и он виден. Теперь новый экран
    появляется сразу, а прежний исчезает следующим запросом.
    Побочная выгода: если отправка не удалась, прежний экран остаётся —
    человек видит меню, а не пустой чат с ошибкой.

    Уборка — без исключений: если сообщения уже нет, это не ошибка, а обычный
    случай после очистки переписки.
    """
    previous = (_screen.get(chat_id), _transient.get(chat_id))
    kind = rich.kind_of(content)
    sent = await _send_screen(bot, chat_id, content, reply_markup)
    if sent is None:
        # Дальше идти некуда: меню должно быть видно. Прежний экран при этом
        # НЕ трогаем — он лучше пустоты.
        logger.error("меню не отправлено в чат %s: Telegram не вернул сообщение", chat_id)
        return None
    remember_screen(chat_id, sent.message_id, kind=kind)
    _transient.pop(chat_id, None)
    for message_id in previous:
        if message_id is None or message_id == sent.message_id:
            continue
        await _delete_quietly(bot, chat_id, message_id)
    logger.info("меню отправлено: сообщение %s в чат %s", sent.message_id, sent.chat.id)
    return sent


async def _delete_quietly(bot: Bot, chat_id: int, message_id: int) -> None:
    """Удалить сообщение, не считая его отсутствие ошибкой.

    Удалять нечего — обычный случай: человек мог очистить переписку, а
    сообщение старше 48 часов Telegram не отдаёт вовсе. Ни то, ни другое
    не повод ломать сценарий, ради которого нажали кнопку.
    """
    try:
        await bot.delete_message(chat_id, message_id)
        logger.info("прежнее сообщение %s убрано", message_id)
    except TelegramBadRequest as exc:
        logger.debug("сообщение %s не удалено: %s", message_id, exc)
    except Exception as exc:  # noqa: BLE001 — уборка не должна ломать сценарий
        logger.debug("сообщение %s не удалено: %s", message_id, exc)


async def drop_transient(bot: Bot, chat_id: int) -> None:
    """Удалить прошлую служебную реплику, если она ещё существует.

    Ошибку удаления глотаем осознанно: реплику могли уже удалить вручную,
    а сообщение старше 48 часов Telegram удалять не даёт. Ни то, ни другое
    не повод ломать сценарий, ради которого человек нажал кнопку.
    """
    message_id = _transient.pop(chat_id, None)
    if message_id is None:
        return
    try:
        await bot.delete_message(chat_id, message_id)
    except TelegramBadRequest as exc:
        logger.debug("служебная реплика %s не удалена: %s", message_id, exc)
    except Exception as exc:  # noqa: BLE001 — уборка не должна ломать сценарий
        logger.debug("служебная реплика %s не удалена: %s", message_id, exc)


async def drop_incoming(message: Message) -> None:
    """Удалить сообщение человека, смысл которого исчерпан.

    Вызывается только там, где сообщение было частью сценария: введённый
    адрес, URL, номер инвойса. Вне сценария сообщения не трогаются.
    """
    try:
        await message.delete()
    except Exception as exc:  # noqa: BLE001
        logger.debug("сообщение %s не удалено: %s", message.message_id, exc)


async def safe_edit(
    message: Message, content: Screen, reply_markup: InlineKeyboardMarkup | None = None
) -> None:
    """Показать экран. Перед этим убирается прошлая служебная реплика.

    Уборка именно здесь, а не в каждом обработчике: любой переход по кнопке
    означает, что предыдущий результат больше не нужен. Одно место — одно
    правило, и забыть его в новом обработчике невозможно.

    Здесь же убирается и прошлый ЭКРАН, если нажали кнопку на другом
    сообщении: экраном становится то, по чему нажали, а прежнее уходит.
    Без этого панели копились стопкой (см. `drop_screen`).

    ВИД ЭКРАНА. Если нажатое сообщение — экран другого вида (rich против
    обычного), править его этим способом нельзя: сразу показываем новый
    экран и убираем нажатый, не тратя заведомо неудачный запрос.
    """
    kind = rich.kind_of(content)
    if (
        message.chat is not None
        and _screen.get(message.chat.id) == message.message_id
        and known_screen_kind(message.chat.id) != kind
    ):
        await show_screen(message, content, reply_markup)
        return
    if message.bot is not None and message.chat is not None:
        await drop_transient(message.bot, message.chat.id)
        await drop_screen(message.bot, message.chat.id, keep=message.message_id)
        remember_screen(message.chat.id, message.message_id, kind=kind)
    try:
        await _edit_screen(message, content, reply_markup)
        logger.info("экран обновлён: сообщение %s", message.message_id)
    except TelegramBadRequest as exc:
        if "message is not modified" in str(exc):
            # Самый коварный исход: обработчик отработал, ошибки нет, а человек
            # не видит НИЧЕГО, потому что текст оказался тем же. Без этой
            # строки в журнале такой случай неотличим от «бот завис» —
            # и владелец, и я смотрим на молчащий экран и не понимаем, где
            # искать. Теперь видно: правка была, менять было нечего.
            logger.info(
                "экран не изменился (текст тот же): сообщение %s",
                message.message_id,
            )
            return
        # ЛЮБОЙ другой отказ правки означает одно: править это сообщение нельзя.
        # Раньше здесь сравнивался ТЕКСТ ошибки Telegram («message can't be
        # edited», «message to edit not found»), и это было ловушкой: у Telegram
        # формулировок несколько («cannot be edited», «there is no text to edit»
        # и т. д.), и незнакомая формулировка пролетала мимо ветки — исключение
        # уходило в общий обработчик, человек видел «внутренняя ошибка», а экран
        # не появлялся. Теперь решение не зависит от текста: не вышло править —
        # покажем новый экран и уберём нажатый (это делает `show_screen`).
        if message.chat is not None:
            _screen.pop(message.chat.id, None)
            _screen_kind.pop(message.chat.id, None)
        logger.info(
            "экран не отредактировать (%s) — отправляю новым сообщением",
            str(exc)[:80],
        )
        await show_screen(message, content, reply_markup)


async def say(
    message: Message, text: str, reply_markup: InlineKeyboardMarkup | None = None
) -> Message | None:
    """Служебная реплика вместо экрана: живёт до следующего действия.

    Используется для результатов, которые не являются экраном: подтверждений,
    предупреждений, ошибок. Прошлая реплика при этом удаляется, поэтому
    в переписке всегда не больше одной.

    ПОРЯДОК ТОТ ЖЕ, ЧТО У ЭКРАНА: сначала новая реплика, потом уборка старой.
    Наоборот на полсекунды оставался пустой низ чата — тот же видимый зазор
    между удалением и отправкой, что и при перерисовке меню.
    """
    chat_id = message.chat.id if message.chat is not None else None
    previous = _transient.get(chat_id) if chat_id is not None else None
    sent = await message.answer(text, reply_markup=reply_markup)
    remember_transient(sent.chat.id, sent.message_id)
    if (
        chat_id is not None
        and previous is not None
        and previous != sent.message_id
        and message.bot is not None
    ):
        await _delete_quietly(message.bot, chat_id, previous)
    return sent


async def finish_scenario(
    message: Message, text: str, reply_markup: InlineKeyboardMarkup | None = None
) -> Message | None:
    """Закончить сценарий с вводом текста: убрать приглашение, показать итог.

    ЗАЧЕМ ОТДЕЛЬНАЯ ФУНКЦИЯ. В сценариях с вводом текста приглашение почти
    всегда становится ЭКРАНОМ (`safe_edit`), а итог отправляется служебной
    репликой (`say`). Реплика убирает прошлую РЕПЛИКУ, но не экран — и
    приглашение остаётся висеть рядом с успехом: два экрана про одно действие,
    причём верхний предлагает сделать то, что уже сделано. Ошибка находилась
    на живом использовании по очереди в каждом новом сценарии — кошелёк,
    адрес пульта, поиск счёта, вебхук, счёт из меню, — потому что правило
    («экран после сценария убрать») жило в головах, а не в коде.

    Теперь это одно место. Приглашение убирается через `drop_screen`, и его
    отсутствие не считается ошибкой: сценарий мог начаться с команды, когда
    экрана не было вовсе.

    ПОРЯДОК: итог отправляется ПЕРВЫМ, приглашение убирается вторым. Наоборот
    оставляло полсекунды, когда в чате нет ни приглашения, ни результата.
    """
    sent = await say(message, text, reply_markup=reply_markup)
    if message.bot is not None and message.chat is not None:
        await drop_screen(message.bot, message.chat.id)
    return sent


async def alert(callback: CallbackQuery, message: str) -> None:
    """Показать причину отказа, не ломая текущий экран."""
    await callback.answer(message[:ALERT_LIMIT], show_alert=True)


async def report_error(target: Message | CallbackQuery, error: Exception) -> None:
    """Единая реакция на доменную ошибку.

    Ошибка — это служебная реплика, а не экран: она должна исчезнуть, как
    только человек сделает следующий шаг, а не остаться в переписке навсегда.
    """
    text = texts.error_text(str(error))
    if isinstance(target, CallbackQuery):
        if target.message is not None:
            await say(target.message, text)
        await target.answer()
    else:
        await say(target, text)
