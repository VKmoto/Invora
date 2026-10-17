"""Поддержка: обращение мерчанта уходит владельцу сервиса, ответ — обратно.

ЗАЧЕМ ЭТО ЗДЕСЬ. На главной странице было написано «напишите в бота —
отвечает человек, а не автоответчик», а в боте не было ничего: сообщение
мерчанта молча повисало. Обещание на сайте, которого нельзя выполнить в боте,
хуже отсутствия обещания — владелец увидел это сам.

КАК УСТРОЕНО. Две стороны, и обе через бота — второго канала не заводим:

1. Мерчант нажимает «Поддержка», пишет текст. Бот отправляет его владельцу
   (список `INVORA_ADMIN_TELEGRAM_IDS`) с пометкой, кто это и какой у него
   идентификатор.
2. Владелец ОТВЕЧАЕТ В БОТЕ ОТВЕТОМ НА ЭТО СООБЩЕНИЕ (обычный reply). Бот
   находит по номеру сообщения, кому отвечать, и отправляет текст мерчанту
   в тот же чат.

ПОЧЕМУ КАРТА В ПАМЯТИ. Соответствие «сообщение владельцу → чат мерчанта»
живёт в памяти процесса. Перезапуск его теряет: ответ на старое обращение
после перезапуска не найдёт адресата, и бот скажет об этом владельцу, а не
промолчит. База ради этого не нужна: обращения не являются данными сервиса
(это переписка), а таблицу ради удобства ответа заводить дороже, чем сказать
«ответьте ещё раз».
"""

from __future__ import annotations

import logging

from aiogram import F, Router
from aiogram.filters import StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from invora.bot import keyboards, texts, ui
from invora.bot.states import SupportForm
from invora.core.config import Settings
from invora.db.models import Merchant, MerchantStatus
from invora.i18n import t

logger = logging.getLogger(__name__)

router = Router(name="support")

#: Номер сообщения в чате владельца → чат мерчанта, которого можно ждать.
#: Ключ составной: у нескольких владельцев сообщения нумеруются независимо.
_reply_to: dict[tuple[int, int], int] = {}


def reset_support_tracking() -> None:
    """Забыть адресатов ответа. Нужно проверкам и перезапуску."""
    _reply_to.clear()


def remember_owner_message(*, admin_chat_id: int, message_id: int, merchant_chat_id: int) -> None:
    _reply_to[(admin_chat_id, message_id)] = merchant_chat_id


def owner_message_target(*, admin_chat_id: int, message_id: int) -> int | None:
    return _reply_to.get((admin_chat_id, message_id))


@router.callback_query(F.data == "menu:support")
async def start_support(
    callback: CallbackQuery, merchant: Merchant, state: FSMContext
) -> None:
    """Начать обращение: объяснить, что произойдёт, и ждать текст."""
    await state.set_state(SupportForm.message)
    if callback.message is not None:
        await ui.safe_edit(
            callback.message,
            texts.support_ask_text(merchant),
            keyboards.cancel_only(),
        )
    await callback.answer()


@router.message(StateFilter(SupportForm.message), F.text, ~F.text.startswith("/"))
async def receive_support(
    message: Message,
    merchant: Merchant,
    state: FSMContext,
    settings: Settings,
) -> None:
    """Отправить обращение владельцу и подтвердить мерчанту.

    Если владельцев не настроено, честно говорим об этом: молчание после
    «отправил» хуже отказа — мерчант будет ждать ответа, которого не будет.
    """
    text = (message.text or "").strip()
    await ui.drop_incoming(message)
    admins = list(settings.admin_telegram_ids or [])
    if not admins:
        await state.clear()
        await ui.finish_scenario(
            message,
            texts.support_unavailable_text(),
            reply_markup=keyboards.back_to_menu(),
        )
        return

    delivered = 0
    for admin_id in admins:
        try:
            sent = await message.bot.send_message(
                admin_id, texts.support_owner_text(merchant, text)
            )
        except Exception as exc:  # noqa: BLE001 — владелец мог не открыть бота
            logger.warning("обращение не доставлено владельцу %s: %s", admin_id, exc)
            continue
        remember_owner_message(
            admin_chat_id=admin_id,
            message_id=sent.message_id,
            merchant_chat_id=message.chat.id,
        )
        delivered += 1

    await state.clear()
    if not delivered:
        await ui.finish_scenario(
            message,
            texts.support_unavailable_text(),
            reply_markup=_reply_markup_for(merchant),
        )
        return
    logger.info("обращение мерчанта %s доставлено владельцам: %s", merchant.id, delivered)
    await ui.finish_scenario(
        message,
        texts.support_sent_text(),
        reply_markup=_reply_markup_for(merchant),
    )


def _reply_markup_for(merchant: Merchant):
    """Куда вернуться после обращения.

    «В меню» — только тому, у кого меню ЕСТЬ. Приостановленному эта кнопка
    вела бы в отказ: у него нет ни меню, ни доступа, и вместо ответа на своё
    обращение он получил бы вторую порцию «доступ приостановлен». Кнопки нет
    вовсе — это честнее, чем кнопка, которая не работает.
    """
    if merchant.status is MerchantStatus.ACTIVE:
        return keyboards.back_to_menu()
    return None


@router.message(F.reply_to_message, F.text)
async def owner_reply(
    message: Message, merchant: Merchant, settings: Settings
) -> None:
    """Ответ владельца на обращение: отправить мерчанту в тот же чат.

    Проверяется, что ответил именно владелец: иначе любой, кто окажется
    в чате с ботом, мог бы писать от его имени. И что сообщение — ответ
    на известное обращение: иначе отвечать некому.
    """
    admins = set(settings.admin_telegram_ids or [])
    if merchant.telegram_id not in admins:
        # Не владелец: обычный ответ в боте не наше дело, пропускаем дальше.
        return
    reply_to = message.reply_to_message
    target_chat = None
    if reply_to is not None:
        target_chat = owner_message_target(
            admin_chat_id=message.chat.id, message_id=reply_to.message_id
        )
    if target_chat is None:
        await message.answer(t("support.reply_unknown"))
        return
    try:
        await message.bot.send_message(
            target_chat, t("support.reply_delivered", text=message.text or "")
        )
    except Exception as exc:  # noqa: BLE001 — мерчант мог заблокировать бота
        logger.warning("ответ поддержки не доставлен в %s: %s", target_chat, exc)
        await message.answer(t("support.reply_failed"))
        return
    await message.answer(t("support.reply_sent"))
