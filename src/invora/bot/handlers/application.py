"""Заявка на проверку: три коротких вопроса и отправка.

ЗАЧЕМ ЭТОТ МОДУЛЬ. Пока заявки не было, владелец одобрял по номеру
и названию бота, то есть наугад, — а сама модерация была обещанием, которого
нечем выполнить. Здесь человек рассказывает, что продаёт, куда ведут платежи
и как устроен поток; по этому владелец и принимает решение.

ПОЧЕМУ ОТДЕЛЬНЫЙ РОУТЕР, А НЕ ЭКРАН В МЕНЮ. Мерчант в статусах «ждёт
проверки» и «отклонён» не проходит дальше middleware: меню ему не показывается,
потому что оно обещало бы то, чего он пока не может. Значит, и жить этот
сценарий должен отдельно — и middleware обязан пропускать к нему апдейты
(см. `bot/middlewares._application_update`).

ЧЕРНОВИК ЖИВЁТ В СОСТОЯНИИ ДИАЛОГА. Правка одного поля не должна требовать
повторного заполнения всей заявки — правило владельца. Поэтому каждое
изменение сначала ложится в данные FSM и только потом, по кнопке «Отправить»,
уходит в базу: иначе недособранная заявка попадала бы владельцу в очередь.
"""

from __future__ import annotations

import logging
from collections.abc import Callable

from aiogram import F, Router
from aiogram.filters import StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from invora.bot import admin_keyboards, admin_texts, keyboards, texts, ui
from invora.bot.states import ApplicationForm, state_name
from invora.core.config import Settings
from invora.db.models import Merchant, MerchantStatus
from invora.i18n import DEFAULT_LANGUAGE, language, t
from invora.services.merchants import (
    Application,
    MerchantError,
    application_of,
    clean_application,
    clean_flow,
    clean_link,
    clean_what,
    save_application,
)

logger = logging.getLogger(__name__)

router = Router(name="application")

#: Поля заявки: имя → проверка значения. Порядок задаёт и порядок заполнения.
FIELDS: dict[str, Callable[[str], str]] = {
    "what": clean_what,
    "link": clean_link,
    "flow": clean_flow,
}

#: Состояния, в которых заявку можно править. Оба — «доступ не открыт»:
#: одобренному форма не нужна, он работает.
EDITABLE = (MerchantStatus.PENDING, MerchantStatus.REJECTED)


def _draft_of(merchant: Merchant, data: dict) -> Application:
    """Черновик заявки: значение из диалога, а если его нет — из базы.

    Именно так, а не «если черновик пуст — взять базу»: человек мог изменить
    одно поле, и остальные два обязаны остаться записанными, иначе отправка
    потребовала бы заполнять заново всё.
    """
    stored = application_of(merchant)
    return Application(
        what=str(data.get("app_what") or stored.what),
        link=str(data.get("app_link") or stored.link),
        flow=str(data.get("app_flow") or stored.flow),
    )


def _empty(draft: Application) -> bool:
    return not (draft.what.strip() or draft.link.strip() or draft.flow.strip())


async def _render(callback: CallbackQuery, merchant: Merchant, data: dict) -> None:
    """Показать экран заявки: что записано и что с этим можно сделать."""
    draft = _draft_of(merchant, data)
    rejected = merchant.status is MerchantStatus.REJECTED
    if _empty(draft):
        # Заявки нет вовсе: нечего показывать, кроме приглашения заполнить.
        text = t("app.intro")
        markup = keyboards.application_entry(filled=False, rejected=rejected)
    else:
        text = texts.application_text(
            draft,
            submitted_at=merchant.application_at,
            rejected_reason=(
                (merchant.application_reject_reason or "") if rejected else None
            ),
        )
        markup = keyboards.application_menu(
            submitted=merchant.application_at is not None
        )
    if callback.message is not None:
        await ui.safe_edit(callback.message, text, markup)


async def _refuse(target: CallbackQuery) -> None:
    """Отказать, если заявку заполнять уже не нужно.

    Кнопка могла прийти из старого сообщения: одобрили, пока человек думал.
    Молча показать форму значило бы обещать модерацию, которой не будет.
    """
    await ui.alert(target, t("app.closed"))


def _editable(merchant: Merchant) -> bool:
    return merchant.status in EDITABLE


@router.callback_query(F.data == "app:start")
async def start(
    callback: CallbackQuery, merchant: Merchant, state: FSMContext
) -> None:
    """Заполнение с нуля: спрашиваем по одному вопросу, по порядку."""
    if not _editable(merchant):
        await _refuse(callback)
        return
    logger.info("заявка: мерчант %s начал заполнение", merchant.id)
    await state.clear()
    # Признак «идём цепочкой»: после ответа спрашиваем следующее ПУСТОЕ поле,
    # а не показываем экран после каждого шага. Заполнение с нуля — это три
    # вопроса подряд; правка одного поля — один (см. `ask_field`).
    await state.update_data(app_chain=True)
    await state.set_state(ApplicationForm.what)
    if callback.message is not None:
        await ui.safe_edit(
            callback.message, t("app.ask.what"), keyboards.application_prompt()
        )
    await callback.answer()


@router.callback_query(F.data.startswith("app:field:"))
async def ask_field(
    callback: CallbackQuery, merchant: Merchant, state: FSMContext
) -> None:
    """Правка одного поля: вопрос и сразу обратно к заявке.

    Цепочка выключается намеренно: человек меняет одну строку, и заставлять
    его отвечать на остальные два вопроса — ровно то, от чего правило
    владельца и защищает.
    """
    if not _editable(merchant):
        await _refuse(callback)
        return
    name = callback.data.rsplit(":", 1)[-1]
    if name not in FIELDS:
        await ui.alert(callback, t("alert.bad_choice"))
        return
    logger.info("заявка: мерчант %s правит поле %s", merchant.id, name)
    await state.update_data(app_chain=False)
    await state.set_state(getattr(ApplicationForm, name))
    if callback.message is not None:
        await ui.safe_edit(
            callback.message, t(f"app.ask.{name}"), keyboards.application_prompt()
        )
    await callback.answer()


@router.callback_query(F.data == "app:show")
async def show(
    callback: CallbackQuery, merchant: Merchant, state: FSMContext
) -> None:
    """Экран заявки. Здесь же — возврат из вопроса (кнопка «Назад»)."""
    if not _editable(merchant):
        await _refuse(callback)
        return
    # Состояние сбрасывается: возврат к заявке означает «вопрос отменён».
    # Иначе следующее обычное сообщение человека молча ушло бы в поле,
    # которого он уже не заполняет.
    await state.set_state(None)
    data = await state.get_data()
    await _render(callback, merchant, data)
    await callback.answer()


@router.message(
    StateFilter(ApplicationForm.what, ApplicationForm.link, ApplicationForm.flow),
    F.text,
    ~F.text.startswith("/"),
)
async def receive_field(
    message: Message,
    state: FSMContext,
    session: AsyncSession,
    merchant: Merchant,
) -> None:
    """Принять значение одного поля и решить, что показать дальше."""
    current = state_name(await state.get_state())
    name = current.rsplit(":", 1)[-1]
    cleaner = FIELDS.get(name)
    # Присланный текст — часть сценария: после разбора он в переписке не нужен.
    await ui.drop_incoming(message)
    # Одобрить могли ПОКА человек заполнял: тогда форма больше не нужна,
    # и сохранять ответ в никуда (а тем более показывать экран заявки)
    # значило бы обещать модерацию, которой уже не будет.
    if not _editable(merchant):
        await state.clear()
        await ui.finish_scenario(
            message, t("app.closed"), keyboards.back_to_menu()
        )
        return
    if cleaner is None:
        await state.set_state(None)
        await ui.show_screen(
            message, t("alert.session_expired"), keyboards.application_prompt()
        )
        return

    data = await state.get_data()
    try:
        value = cleaner(message.text or "")
    except MerchantError as exc:
        # Состояние не сбрасываем: человек может прислать другое значение.
        await ui.say(
            message,
            texts.error_text(str(exc)),
            reply_markup=keyboards.application_prompt(),
        )
        return

    data[f"app_{name}"] = value
    await state.update_data(**{f"app_{name}": value})
    draft = _draft_of(merchant, data)

    if data.get("app_chain"):
        nxt = next((field for field in FIELDS if not getattr(draft, field)), None)
        if nxt is not None:
            await state.set_state(getattr(ApplicationForm, nxt))
            await ui.show_screen(
                message, t(f"app.ask.{nxt}"), keyboards.application_prompt()
            )
            return
        await state.update_data(app_chain=False)

    # Вопрос отвечен — состояние снимается. Без этого следующее обычное
    # сообщение человека молча ушло бы в поле, которое он уже заполнил,
    # и «ответ» на него он бы не увидел.
    await state.set_state(None)

    # Экран заявки показывается на месте вопроса (`show_screen` правит
    # сохранённый экран), поэтому в переписке остаётся один экран, а не
    # «приглашение» и «итог» одновременно.
    rejected = merchant.status is MerchantStatus.REJECTED
    await ui.show_screen(
        message,
        texts.application_text(
            draft,
            submitted_at=merchant.application_at,
            rejected_reason=(
                (merchant.application_reject_reason or "") if rejected else None
            ),
        ),
        keyboards.application_menu(submitted=merchant.application_at is not None),
    )
    logger.info("заявка: мерчант %s заполнил поле %s", merchant.id, name)


@router.callback_query(F.data == "app:submit")
async def submit(
    callback: CallbackQuery,
    merchant: Merchant,
    state: FSMContext,
    session: AsyncSession,
    settings: Settings,
) -> None:
    """Отправить заявку и сказать об этом владельцу.

    Порядок важен: сначала запись, потом уведомление. Обратный порядок
    означал бы «владелец получил заявку, которой в базе нет», — ровно та
    ошибка, из-за которой решение по заявке однажды приняли бы по устаревшему
    тексту.
    """
    if not _editable(merchant):
        await _refuse(callback)
        return
    data = await state.get_data()
    draft = _draft_of(merchant, data)
    try:
        clean = clean_application(what=draft.what, link=draft.link, flow=draft.flow)
        saved = await save_application(session, merchant, clean)
    except MerchantError as exc:
        # Причина отказа остаётся на экране заявки: toast исчезает, а человеку
        # нужно видеть, что именно не так, пока он правит.
        await ui.alert(callback, str(exc))
        return

    if not saved.changed:
        # Ничего не изменилось: ни записи, ни уведомления владельцу.
        # Сообщение об этом — ответ на нажатие, а не новый экран.
        await callback.answer(t("app.unchanged"), show_alert=True)
        return

    await session.commit()
    await state.clear()
    await _notify_owners(
        session, callback.bot, merchant, settings, updated=not saved.first
    )
    logger.info(
        "заявка мерчанта %s отправлена (%s)",
        merchant.id,
        "впервые" if saved.first else "обновление",
    )
    if callback.message is not None:
        await ui.safe_edit(
            callback.message,
            t("app.sent"),
            keyboards.application_entry(filled=True, rejected=False),
        )
    await callback.answer(t("app.sent_short"))


async def _notify_owners(
    session: AsyncSession,
    bot,
    merchant: Merchant,
    settings: Settings,
    *,
    updated: bool,
) -> None:
    """Уведомить владельцев о заявке — каждого на его языке.

    Каждому отдельно, а не одной строкой на всех: язык берётся у получателя,
    и общая строка была бы на языке первого владельца (та же ошибка уже
    разбиралась в тревогах сервиса, см. `services/alerts`).

    Ошибку отправки не пробрасываем: заявка уже записана. Владелец увидит её
    в очереди, а в журнале останется строка о неудаче.
    """
    owners = list(settings.admin_telegram_ids or [])
    if not owners or bot is None:
        logger.warning("уведомление о заявке не отправлено: владельцы не настроены")
        return

    rows = (
        await session.execute(select(Merchant).where(Merchant.telegram_id.in_(owners)))
    ).scalars()
    languages = {
        owner.telegram_id: owner.language for owner in rows if owner.language
    }
    for owner_id in owners:
        with language(languages.get(owner_id) or DEFAULT_LANGUAGE):
            text = admin_texts.application_notice_text(merchant, updated=updated)
        try:
            await bot.send_message(
                owner_id, text, reply_markup=admin_keyboards.pending_jump()
            )
        except Exception as exc:  # noqa: BLE001 — заявка уже записана
            logger.warning("уведомление о заявке не ушло владельцу %s: %s", owner_id, exc)
