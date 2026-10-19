"""Обработчики админ-пульта.

Пульт — скрытая ветка того же бота. Отдельный бот означал бы второй токен,
второй процесс и вдвое больше расходов при том же результате.

ДОСТУП. Решается в `middlewares.MerchantMiddleware`: список владельцев берётся
из `INVORA_ADMIN_TELEGRAM_IDS`. Постороннему команда `/admin` не отвечает
вообще — не «доступ запрещён», а именно молчание: сообщение «нельзя» само
сообщает, что такая дверь существует.

ДЕЙСТВИЯ. Опасное действие (приостановка) требует подтверждения отдельным
нажатием, а не выполняется сразу: приостановленный мерчант перестаёт принимать
платежи, и отменить это «нажатием назад» нельзя. Каждое действие пишется
в журнал — кто, что, когда и с кем.
"""

from __future__ import annotations

import logging

from aiogram import F, Router
from aiogram.filters import Command, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message
from sqlalchemy.ext.asyncio import AsyncSession

from invora.bot import admin_keyboards as keyboards
from invora.bot import admin_texts as texts
from invora.bot import keyboards as merchant_keyboards
from invora.bot import texts as merchant_texts
from invora.bot import ui
from invora.i18n import language, package_title, recipient, t
from invora.bot.states import AdminForm
from invora.core.config import Settings
from invora.core.money import format_raw
from invora.db.models import Merchant, MerchantStatus, WatchedKind
from invora.services import admin as service
from invora.services import vault as service_vault
from invora.services.merchants import application_of

logger = logging.getLogger(__name__)

router = Router(name="invora-admin")

#: Номер страницы зашит в callback_data, поэтому приходит извне и может быть
#: любым. Ограничение сверху — чтобы «admin:merchants:999999» не заставлял
#: базу считать offset на миллионы строк.
MAX_PAGE = 10_000

#: Потолок письма мерчанту. Telegram не принимает текст длиннее 4096 знаков,
#: а рамка сообщения («сообщение от владельца сервиса») забирает часть.
#: Отказ случается ДО отправки: узнать о пределе после набора — обидно,
#: а обрезать чужие слова молча нельзя.
MERCHANT_MESSAGE_LIMIT = 3500


def _page_of(value: str) -> int:
    """Номер СТРАНИЦЫ из callback_data.

    Отдельно от `_id_of`, и это не педантизм: страницу ограничивать сверху
    можно, а идентификатор — нельзя. Общий помощник с потолком 10 000 тихо
    превращал бы «мерчант 12345» в «мерчант 10000», то есть показывал
    НЕ ТОГО мерчанта вместо отказа. Найдено при перечитывании своего кода.
    """
    try:
        return max(0, min(int(value), MAX_PAGE))
    except (TypeError, ValueError):
        return 0


def _id_of(value: str) -> int:
    """Идентификатор записи из callback_data. Ограничивается только снизу."""
    try:
        return max(0, int(value))
    except (TypeError, ValueError):
        return 0


@router.message(Command("admin"))
async def cmd_admin(
    message: Message,
    session: AsyncSession,
    is_admin: bool,
    merchant: Merchant,
    settings: Settings,
) -> None:
    if not is_admin:
        # Молчание, а не отказ: «нельзя» само сообщает, что дверь есть.
        # В журнал при этом пишется всё, что нужно для разбора: кто пытался
        # и сколько владельцев видит бот. Первое, что проверяют в такой
        # ситуации, — переменную с ID, и ответ на это должен быть в журнале,
        # а не в голове.
        logger.warning(
            "не-владелец %s попытался открыть пульт. Владельцев настроено: %s (%s)",
            merchant.telegram_id,
            len(settings.admin_telegram_ids),
            ", ".join(str(item) for item in settings.admin_telegram_ids) or "—",
        )
        return
    await ui.drop_incoming(message)
    await _render_menu(message, session)


@router.message(Command("digest"))
async def cmd_digest(
    message: Message, session: AsyncSession, is_admin: bool
) -> None:
    """Прислать сводку о заявках немедленно.

    Сводка приходит сама каждый день в 10:00 МСК, но проверить её на живом
    боте иначе можно только на следующее утро — а проверять надо тогда,
    когда о ней вспомнили. Посторонним — молчание, как у `/admin`: «нельзя»
    само сообщает, что дверь есть.
    """
    if not is_admin:
        return
    await ui.drop_incoming(message)
    digest = await service.pending_digest(session)
    await ui.say(
        message,
        texts.pending_digest_text(digest),
        reply_markup=keyboards.pending_jump(),
    )


@router.callback_query(F.data == "admin:main")
async def show_menu(
    callback: CallbackQuery, session: AsyncSession, is_admin: bool
) -> None:
    if not is_admin or callback.message is None:
        await callback.answer(t("alert.unavailable"), show_alert=True)
        return
    await _render_menu(callback.message, session)
    await callback.answer()


@router.callback_query(F.data == "admin:networks")
async def show_networks(
    callback: CallbackQuery, session: AsyncSession, is_admin: bool, settings: Settings
) -> None:
    if not is_admin or callback.message is None:
        await callback.answer(t("alert.unavailable"), show_alert=True)
        return
    states = await service.network_states(session)
    enabled = _enabled_networks(settings)
    await ui.safe_edit(
        callback.message,
        texts.networks_text(states, {}, enabled),
        keyboards.networks(heads_loaded=False),
    )
    await callback.answer()


@router.callback_query(F.data == "admin:check")
async def check_chains(
    callback: CallbackQuery, session: AsyncSession, is_admin: bool, settings: Settings
) -> None:
    """Живая проверка сетей: запрос к каждой включённой.

    Отдельной кнопкой, а не частью сводки: это сетевые запросы, и делать их
    при каждом открытии экрана значило бы дёргать все сети ради любопытства.
    """
    if not is_admin or callback.message is None:
        await callback.answer(t("alert.unavailable"), show_alert=True)
        return
    await callback.answer(t("adm.networks.polling"))
    states = await service.network_states(session)
    # Транзакция закрывается до опроса сетей: см. пояснение в show_vault.
    await session.commit()
    heads = await service.chain_heads(settings)
    await ui.safe_edit(
        callback.message,
        texts.networks_text(states, heads, _enabled_networks(settings)),
        keyboards.networks(heads_loaded=True),
    )


@router.callback_query(F.data.startswith("admin:merchants:"))
async def show_merchants(
    callback: CallbackQuery, session: AsyncSession, is_admin: bool
) -> None:
    if not is_admin or callback.message is None:
        await callback.answer(t("alert.unavailable"), show_alert=True)
        return
    page = _page_of(callback.data.rsplit(":", 1)[1])
    await _render_merchants(callback.message, session, page)
    await callback.answer()


@router.callback_query(F.data.startswith("admin:merchant:"))
async def show_merchant(
    callback: CallbackQuery, session: AsyncSession, is_admin: bool
) -> None:
    if not is_admin or callback.message is None:
        await callback.answer(t("alert.unavailable"), show_alert=True)
        return
    merchant_id = _id_of(callback.data.rsplit(":", 1)[1])
    card = await service.merchant_card(session, merchant_id)
    if card is None:
        await callback.answer(t("adm.merchant.not_found"), show_alert=True)
        return
    is_active = card.merchant.status is MerchantStatus.ACTIVE
    await ui.safe_edit(
        callback.message,
        texts.merchant_card_text(card),
        keyboards.merchant_card(merchant_id=merchant_id, is_active=is_active, page=0),
    )
    await callback.answer()


@router.callback_query(F.data.startswith("admin:write:"))
async def ask_write(
    callback: CallbackQuery, session: AsyncSession, state: FSMContext, is_admin: bool
) -> None:
    """Спросить текст письма мерчанту.

    Сценарий с вводом текста, а не готовые фразы: вопрос при проверке почти
    всегда конкретный («в заявке VPN, а в боте продаются ключи — что из
    этого верно?»), и шаблонов на все случаи не бывает.
    """
    if not is_admin or callback.message is None:
        await callback.answer(t("alert.unavailable"), show_alert=True)
        return
    merchant = await session.get(Merchant, _id_of(callback.data.rsplit(":", 1)[1]))
    if merchant is None:
        await callback.answer(t("adm.merchant.not_found"), show_alert=True)
        return
    await state.set_state(AdminForm.write_merchant)
    # Номер, а не объект: между приглашением и ответом владелец мог открыть
    # другого мерчанта, а «написать не тому» — это чужая переписка.
    await state.update_data(write_merchant_id=merchant.id)
    await ui.safe_edit(
        callback.message,
        texts.write_prompt_text(merchant),
        keyboards.write_prompt(merchant_id=merchant.id),
    )
    await callback.answer()


@router.message(
    StateFilter(AdminForm.write_merchant), F.text, ~F.text.startswith("/")
)
async def send_write(
    message: Message, state: FSMContext, session: AsyncSession, is_admin: bool
) -> None:
    """Отправить сообщение мерчанту и вернуться в его карточку.

    ПОРЯДОК ВАЖЕН. Текст человека удаляется только ПОСЛЕ успешной отправки:
    если Telegram отказал (мерчант заблокировал бота), сообщение остаётся
    в переписке, состояние не сбрасывается, и повторить можно, не набирая
    заново. Обратный порядок («сначала убрать, потом отправить») уже стоил
    бы владельцу набранного текста ровно в тот момент, когда он нужен.
    """
    if not is_admin:
        await state.clear()
        return
    data = await state.get_data()
    merchant_id = data.get("write_merchant_id")
    if merchant_id is None:
        await state.clear()
        await ui.finish_scenario(
            message, t("alert.session_expired"), keyboards.back_to_admin()
        )
        return
    merchant = await session.get(Merchant, int(merchant_id))
    if merchant is None:
        await state.clear()
        await ui.finish_scenario(
            message, t("adm.merchant.not_found"), keyboards.back_to_admin()
        )
        return

    text = (message.text or "").strip()
    if not text:
        await ui.say(
            message,
            t("adm.write.empty"),
            reply_markup=keyboards.write_prompt(merchant_id=merchant.id),
        )
        return
    if len(text) > MERCHANT_MESSAGE_LIMIT:
        await ui.say(
            message,
            t("adm.write.too_long", limit=MERCHANT_MESSAGE_LIMIT),
            reply_markup=keyboards.write_prompt(merchant_id=merchant.id),
        )
        return

    # Рамка — на языке мерчанта, текст письма — авторский и без перевода.
    can_reply = merchant.status in (MerchantStatus.ACTIVE, MerchantStatus.SUSPENDED)
    with language(recipient(merchant.language)):
        body = merchant_texts.owner_message_text(text, can_reply=can_reply)
    try:
        await message.bot.send_message(
            merchant.telegram_id,
            body,
            reply_markup=merchant_keyboards.support_button() if can_reply else None,
        )
    except Exception as exc:  # noqa: BLE001 — доставка не обязана удаться
        logger.warning("сообщение мерчанту %s не доставлено: %s", merchant.id, exc)
        await ui.say(
            message,
            t("adm.write.failed", reason=texts.esc(str(exc)[:200])),
            reply_markup=keyboards.write_prompt(merchant_id=merchant.id),
        )
        return

    await ui.drop_incoming(message)
    entry = await service.record_action(
        session,
        admin_id=_admin_id(message),
        action="merchant.messaged",
        target=f"merchant:{merchant.id}",
        details=t("adm.audit.messaged"),
    )
    entry.merchant_id = merchant.id
    logger.warning("владелец %s написал мерчанту %s", _admin_id(message), merchant.id)
    await state.clear()
    card = await service.merchant_card(session, merchant.id)
    if card is None:
        await ui.finish_scenario(
            message, t("adm.write.done"), keyboards.back_to_admin()
        )
        return
    await ui.finish_scenario(
        message,
        t("adm.write.done") + "\n\n" + texts.merchant_card_text(card),
        keyboards.merchant_card(
            merchant_id=merchant.id,
            is_active=merchant.status is MerchantStatus.ACTIVE,
            page=0,
        ),
    )


@router.callback_query(F.data.startswith("admin:suspend:") | F.data.startswith("admin:resume:"))
async def ask_status_change(
    callback: CallbackQuery, session: AsyncSession, is_admin: bool
) -> None:
    """Показать, ЧТО произойдёт, и попросить подтверждение."""
    if not is_admin or callback.message is None:
        await callback.answer(t("alert.unavailable"), show_alert=True)
        return
    parts = callback.data.split(":")
    if len(parts) != 3:
        await callback.answer(t("alert.bad_action"))
        return
    _, action, raw_id = parts
    target = MerchantStatus.SUSPENDED if action == "suspend" else MerchantStatus.ACTIVE
    card = await service.merchant_card(session, _id_of(raw_id))
    if card is None:
        await callback.answer(t("adm.merchant.not_found"), show_alert=True)
        return
    row = service.MerchantRow(
        id=card.merchant.id,
        telegram_id=card.merchant.telegram_id,
        title=card.merchant.title,
        status=card.merchant.status,
        plan=getattr(card.merchant.plan, "value", "free"),
        created_at=card.merchant.created_at,
    )
    await ui.safe_edit(
        callback.message,
        texts.confirm_status_text(row, target=target.value),
        keyboards.confirm_status(
            merchant_id=card.merchant.id, target=target.value, page=0
        ),
    )
    await callback.answer()


@router.callback_query(F.data.startswith("admin:apply:"))
async def apply_status_change(
    callback: CallbackQuery,
    session: AsyncSession,
    is_admin: bool,
    merchant: Merchant,
) -> None:
    if not is_admin or callback.message is None:
        await callback.answer(t("alert.unavailable"), show_alert=True)
        return
    parts = callback.data.split(":")
    if len(parts) != 5:
        await callback.answer(t("alert.bad_action"))
        return
    _, _, raw_status, raw_id, _page = parts
    merchant_id = _id_of(raw_id)
    target = (
        MerchantStatus.SUSPENDED if raw_status == "suspended" else MerchantStatus.ACTIVE
    )
    card = await service.merchant_card(session, merchant_id)
    if card is None:
        await callback.answer(t("adm.merchant.not_found"), show_alert=True)
        return

    actor = _admin_id(callback)
    await service.set_merchant_status(
        session, card.merchant, target, admin_id=actor, reason=t("adm.audit.via_console")
    )
    logger.warning(
        "владелец %s перевёл мерчанта %s в состояние %s",
        actor,
        merchant_id,
        target.value,
    )
    updated = await service.merchant_card(session, merchant_id)
    await ui.safe_edit(
        callback.message,
        texts.merchant_card_text(updated or card),
        keyboards.merchant_card(
            merchant_id=merchant_id,
            is_active=target is MerchantStatus.ACTIVE,
            page=0,
        ),
    )
    await callback.answer(t("adm.status.done"))


@router.callback_query(F.data.startswith("admin:pending:"))
async def show_pending(
    callback: CallbackQuery, session: AsyncSession, state: FSMContext, is_admin: bool
) -> None:
    """Очередь заявок на модерацию.

    Состояние сбрасывается: сюда ведёт и «Отмена» в запросе причины, и обычное
    возвращение из очереди. Без сброса начатый отказ продолжал бы ждать текст,
    и следующее обычное сообщение владельца молча ушло бы в причину отказа,
    а само сообщение — в никуда (та же ошибка уже была в сценарии адресов).
    """
    if not is_admin or callback.message is None:
        await callback.answer(t("alert.unavailable"), show_alert=True)
        return
    await state.clear()
    page = _page_of(callback.data.rsplit(":", 1)[1])
    await _render_pending(callback.message, session, page)
    await callback.answer()


@router.callback_query(F.data.startswith("admin:approve:"))
async def approve_pending(
    callback: CallbackQuery, session: AsyncSession, is_admin: bool
) -> None:
    """Одобрить заявку: открыть доступ и сказать об этом мерчанту.

    Действие выполняется сразу, без подтверждения, в отличие от приостановки:
    оно возвращает человеку доступ, а не отбирает его, и ошибиться здесь
    не страшно — приостановка стоит рядом и всегда доступна.
    """
    if not is_admin or callback.message is None:
        await callback.answer(t("alert.unavailable"), show_alert=True)
        return
    merchant = await session.get(Merchant, _id_of(callback.data.rsplit(":", 1)[1]))
    if merchant is None:
        await callback.answer(t("adm.pending.not_found"), show_alert=True)
        return
    if merchant.status is not MerchantStatus.PENDING:
        # Заявку уже разобрали, а кнопка пришла из старого сообщения. Молча
        # переводить в «активен» того, кого только что приостановили, значило
        # бы дать просроченной кнопке право отменять свежее решение.
        await callback.answer(t("adm.pending.already"), show_alert=True)
        return

    actor = _admin_id(callback)
    await service.set_merchant_status(
        session,
        merchant,
        MerchantStatus.ACTIVE,
        admin_id=actor,
        reason=t("adm.audit.approved"),
    )
    logger.warning("владелец %s одобрил заявку мерчанта %s", actor, merchant.id)
    # Фиксация до уведомления: доступ должен быть открыт, даже если отправить
    # сообщение не выйдет. Обратный порядок означал бы «мерчант поздравлён,
    # а статус откатился вместе с упавшей отправкой» — см. пояснение в vault_credit.
    await session.commit()
    await _notify_merchant(callback.bot, merchant, "moderation.approved")
    await callback.answer(t("adm.pending.approved"))
    await _render_pending(callback.message, session, 0)


@router.callback_query(F.data.startswith("admin:reject:"))
async def ask_reject_reason(
    callback: CallbackQuery, session: AsyncSession, state: FSMContext, is_admin: bool
) -> None:
    """Отклонить заявку: сначала причина, потом отказ.

    Причина обязательна, поэтому она спрашивается отдельным шагом, а не
    подставляется из готовых вариантов: «нарушение правил» — это не ответ
    человеку, который не понимает, что произошло.
    """
    if not is_admin or callback.message is None:
        await callback.answer(t("alert.unavailable"), show_alert=True)
        return
    merchant = await session.get(Merchant, _id_of(callback.data.rsplit(":", 1)[1]))
    if merchant is None:
        await callback.answer(t("adm.pending.not_found"), show_alert=True)
        return
    if merchant.status is not MerchantStatus.PENDING:
        await callback.answer(t("adm.pending.already"), show_alert=True)
        return

    row = service.PendingRow(
        id=merchant.id,
        telegram_id=merchant.telegram_id,
        title=merchant.title,
        created_at=merchant.created_at,
    )
    await state.set_state(AdminForm.reject_reason)
    # Номер, а не сам объект: между экраном и ответом объект мог устареть,
    # а «отклонить не того» — это отказ не тому человеку.
    await state.update_data(admin_merchant_id=merchant.id)
    await ui.safe_edit(
        callback.message,
        texts.reject_prompt_text(row),
        keyboards.reject_prompt(),
    )
    await callback.answer()


@router.message(StateFilter(AdminForm.reject_reason), F.text, ~F.text.startswith("/"))
async def receive_reject_reason(
    message: Message,
    state: FSMContext,
    session: AsyncSession,
    is_admin: bool,
) -> None:
    """Принять причину отказа и закрыть заявку.

    Пустую причину не принимаем и состояние НЕ сбрасываем: причину можно
    прислать снова, а переспрашивать экран заявки с начала — это потерянный
    шаг и лишнее нажатие.
    """
    await ui.drop_incoming(message)
    if not is_admin:
        await state.clear()
        return

    data = await state.get_data()
    merchant_id = data.get("admin_merchant_id")
    if merchant_id is None:
        await state.clear()
        await ui.finish_scenario(
            message,
            t("alert.session_expired"),
            reply_markup=keyboards.back_to_admin(),
        )
        return

    merchant = await session.get(Merchant, int(merchant_id))
    if merchant is None or merchant.status is not MerchantStatus.PENDING:
        await state.clear()
        await ui.finish_scenario(
            message,
            t("adm.pending.already"),
            reply_markup=keyboards.back_to_admin(),
        )
        return

    reason = (message.text or "").strip()
    if not reason:
        # Приглашение причины остаётся: сценарий не оборван, его просто
        # продолжили пустым сообщением.
        await ui.say(
            message,
            t("adm.pending.reason_empty"),
            reply_markup=keyboards.reject_prompt(),
        )
        return
    # Причина сохраняется в журнал и уходит в сообщение, поэтому длина
    # ограничена: простыня на десять экранов не читается ни там, ни там.
    reason = reason[:500]

    actor = _admin_id(message)
    # Состояние `rejected`, а не `suspended`: отклонённый может исправить
    # заявку и отправить её заново, приостановленный — нет. Разница видна
    # и в пульте, и в том, что человеку показывают.
    await service.reject_application(
        session, merchant, admin_id=actor, reason=reason
    )
    logger.warning(
        "владелец %s отклонил заявку мерчанта %s: %s", actor, merchant.id, reason
    )
    await session.commit()
    await _notify_merchant(
        message.bot,
        merchant,
        "moderation.rejected",
        reply_markup=merchant_keyboards.application_entry(
            filled=application_of(merchant).complete, rejected=True
        ),
        reason=texts.esc(reason),
    )
    await state.clear()
    # Возврат в очередь, а не в сводку: заявок обычно несколько, и разбирают
    # их подряд. Подтверждение идёт первой строкой того же экрана — иначе
    # отправленный текст причины выглядел бы как «ничего не произошло».
    per_page = service.PENDING_PER_PAGE
    rows, total = await service.pending_page(session, page=0, per_page=per_page)
    pages = max(1, (total + per_page - 1) // per_page)
    await ui.finish_scenario(
        message,
        texts.pending_text(
            rows,
            page=0,
            total=total,
            pages=pages,
            note=t("adm.pending.rejected_note", number=merchant.id),
        ),
        reply_markup=keyboards.pending_list(rows, page=0, pages=pages),
    )


@router.callback_query(F.data == "admin:journal")
async def show_journal(
    callback: CallbackQuery, session: AsyncSession, is_admin: bool
) -> None:
    if not is_admin or callback.message is None:
        await callback.answer(t("alert.unavailable"), show_alert=True)
        return
    actions = await service.recent_actions(session, limit=texts.ACTIONS_ON_SCREEN)
    await ui.safe_edit(
        callback.message, texts.journal_text(actions), keyboards.back_to_admin()
    )
    await callback.answer()


@router.callback_query(F.data.startswith("admin:invoices:"))
async def show_invoices(
    callback: CallbackQuery, session: AsyncSession, is_admin: bool
) -> None:
    if not is_admin or callback.message is None:
        await callback.answer(t("alert.unavailable"), show_alert=True)
        return
    page = _page_of(callback.data.rsplit(":", 1)[1])
    await _render_invoices(callback.message, session, page)
    await callback.answer()


@router.callback_query(F.data == "admin:find_invoice")
async def ask_invoice_number(
    callback: CallbackQuery, state: FSMContext, is_admin: bool
) -> None:
    """Поиск инвойса по номеру: мерчант присылает номер из своего бота."""
    if not is_admin or callback.message is None:
        await callback.answer(t("alert.unavailable"), show_alert=True)
        return
    await state.set_state(AdminForm.search_invoice)
    await ui.safe_edit(
        callback.message,
        t("adm.invoice.find_prompt"),
        keyboards.back_to_admin(),
    )
    await callback.answer()


@router.message(StateFilter(AdminForm.search_invoice), F.text, ~F.text.startswith("/"))
async def receive_invoice_number(
    message: Message, state: FSMContext, session: AsyncSession, is_admin: bool
) -> None:
    await ui.drop_incoming(message)
    await state.clear()
    if not is_admin:
        return
    row = await service.find_invoice(session, message.text or "")
    # Приглашение «пришлите номер» было экраном: `finish_scenario` убирает его,
    # иначе оно висело бы рядом с найденным счётом.
    if row is None:
        await ui.finish_scenario(
            message,
            t("adm.invoice.not_found"),
            reply_markup=keyboards.back_to_admin(),
        )
        return
    await ui.finish_scenario(
        message, texts.invoices_text([row], page=0, total=1, pages=1),
        reply_markup=keyboards.back_to_admin(),
    )


@router.callback_query(F.data.startswith("admin:unmatched:"))
async def show_unmatched(
    callback: CallbackQuery, session: AsyncSession, is_admin: bool
) -> None:
    if not is_admin or callback.message is None:
        await callback.answer(t("alert.unavailable"), show_alert=True)
        return
    page = _page_of(callback.data.rsplit(":", 1)[1])
    await _render_unmatched(callback.message, session, page)
    await callback.answer()


@router.callback_query(F.data.startswith("admin:unmatched_card:"))
async def show_unmatched_card(
    callback: CallbackQuery, session: AsyncSession, is_admin: bool
) -> None:
    if not is_admin or callback.message is None:
        await callback.answer(t("alert.unavailable"), show_alert=True)
        return
    transfer_id = _id_of(callback.data.rsplit(":", 1)[1])
    row = await _unmatched_row(session, transfer_id)
    if row is None:
        await callback.answer(t("adm.unmatched.not_found"), show_alert=True)
        return
    await ui.safe_edit(
        callback.message,
        texts.unmatched_card_text(row, pending=True),
        keyboards.unmatched_card(transfer_id=transfer_id),
    )
    await callback.answer()


@router.callback_query(F.data.startswith("admin:bind:"))
async def ask_bind(
    callback: CallbackQuery, state: FSMContext, session: AsyncSession, is_admin: bool
) -> None:
    """Запросить номер инвойса. Привязка выполняется только после ответа.

    Двумя шагами, а не кнопкой «привязать к первому подходящему»: зачисление
    денег не на тот заказ — это уже не интерфейсная мелочь, и решать, к какому
    инвойсу относятся деньги, должен человек.
    """
    if not is_admin or callback.message is None:
        await callback.answer(t("alert.unavailable"), show_alert=True)
        return
    transfer_id = _id_of(callback.data.rsplit(":", 1)[1])
    row = await _unmatched_row(session, transfer_id)
    if row is None:
        await callback.answer(t("adm.unmatched.not_found"), show_alert=True)
        return
    await state.set_state(AdminForm.bind_invoice)
    await state.update_data(admin_transfer_id=transfer_id)
    await ui.safe_edit(
        callback.message,
        texts.unmatched_card_text(row, pending=True)
        + t("adm.unmatched.await_invoice"),
        keyboards.bind_prompt(transfer_id=transfer_id),
    )
    await callback.answer()


@router.message(StateFilter(AdminForm.bind_invoice), F.text, ~F.text.startswith("/"))
async def receive_bind(
    message: Message,
    state: FSMContext,
    session: AsyncSession,
    is_admin: bool,
    settings: Settings,
) -> None:
    await ui.drop_incoming(message)
    if not is_admin:
        await state.clear()
        return
    data = await state.get_data()
    transfer_id = data.get("admin_transfer_id")
    if transfer_id is None:
        await state.clear()
        await ui.finish_scenario(
            message, t("alert.session_expired"),
            reply_markup=keyboards.back_to_admin(),
        )
        return

    actor = _admin_id(message)
    try:
        transfer, invoice, kind = await service.bind_unmatched_as_admin(
            session,
            unmatched_id=int(transfer_id),
            invoice_public_id=message.text or "",
            admin_id=actor,
        )
    except service.AdminError as exc:
        # Состояние не сбрасываем: номер можно прислать другой.
        await ui.say(
            message,
            t("adm.unmatched.bind_retry", error=texts.esc(exc)),
            reply_markup=keyboards.bind_prompt(transfer_id=int(transfer_id)),
        )
        return

    await state.clear()
    await ui.finish_scenario(
        message,
        t(
            "adm.unmatched.bound",
            number=transfer.id,
            invoice=texts.esc(invoice.public_id),
            kind=texts.esc(kind),
        ),
        reply_markup=keyboards.back_to_admin(),
    )


@router.callback_query(F.data == "admin:queue")
async def show_queue(callback: CallbackQuery, session: AsyncSession, is_admin: bool) -> None:
    if not is_admin or callback.message is None:
        await callback.answer(t("alert.unavailable"), show_alert=True)
        return
    state = await service.queue_state(session)
    await ui.safe_edit(
        callback.message, texts.queue_text(state), keyboards.queue(state)
    )
    await callback.answer()


@router.callback_query(F.data.startswith("admin:requeue:"))
async def requeue(
    callback: CallbackQuery, session: AsyncSession, is_admin: bool
) -> None:
    """Повторить проваленную доставку.

    Повторяем ТОЛЬКО проваленное: доставленное повторять нельзя — мерчант
    получил бы дубль события. Это проверяет сам сервис, и здесь мы его
    не дублируем.
    """
    if not is_admin or callback.message is None:
        await callback.answer(t("alert.unavailable"), show_alert=True)
        return
    delivery_id = _id_of(callback.data.rsplit(":", 1)[1])
    try:
        await service.requeue_delivery_as_admin(
            session, delivery_id=delivery_id, admin_id=_admin_id(callback)
        )
        note = t("adm.queue.requeued")
    except service.AdminError as exc:
        note = str(exc)
    await callback.answer(note[: ui.ALERT_LIMIT])
    state = await service.queue_state(session)
    await ui.safe_edit(
        callback.message, texts.queue_text(state), keyboards.queue(state)
    )


@router.callback_query(F.data == "admin:vault")
async def show_vault(
    callback: CallbackQuery,
    session: AsyncSession,
    state: FSMContext,
    is_admin: bool,
    settings: Settings,
) -> None:
    """Запомненные адреса с живыми балансами.

    Балансы читаются у сети при каждом открытии экрана: смысл этого экрана —
    показать, что на адресах СЕЙЧАС, а не что было при прошлом запуске.
    """
    if not is_admin or callback.message is None:
        await callback.answer(t("alert.unavailable"), show_alert=True)
        return
    # Сюда ведут и «Отмена», и «◀️ К адресам». Состояние надо сбросить:
    # без этого начатое добавление адреса осталось бы жить, и следующее
    # обычное сообщение (например, адрес из другого разговора) молча
    # сохранилось бы как подпись адреса, а само сообщение исчезло.
    await state.clear()
    await callback.answer(t("adm.networks.polling"))
    rows = await service_vault.list_addresses(session)
    business = await service_vault.business_balance(session)
    # Закрываем транзакцию ДО обращения к сети. Иначе соединение с базой
    # простаивает, пока читаются четыре сети, и управляемая база успевает его
    # закрыть: следующая запись падает с «connection is closed». Проверено
    # на живой базе — именно так и произошло.
    await session.commit()
    rows = await service_vault.read_balances(settings, rows)
    await ui.safe_edit(
        callback.message,
        texts.vault_text(rows, business),
        keyboards.vault_list(rows),
    )


@router.callback_query(F.data == "admin:vault_add")
async def vault_choose_network(
    callback: CallbackQuery, state: FSMContext, is_admin: bool
) -> None:
    if not is_admin or callback.message is None:
        await callback.answer(t("alert.unavailable"), show_alert=True)
        return
    await state.set_state(AdminForm.vault_network)
    await ui.safe_edit(
        callback.message,
        t("adm.vault.choose_network"),
        keyboards.vault_networks(),
    )
    await callback.answer()


@router.callback_query(F.data.startswith("admin:vault_net:"))
async def vault_ask_address(
    callback: CallbackQuery, state: FSMContext, is_admin: bool
) -> None:
    if not is_admin or callback.message is None:
        await callback.answer(t("alert.unavailable"), show_alert=True)
        return
    network = callback.data.rsplit(":", 1)[1]
    await state.update_data(vault_network=network)
    await state.set_state(AdminForm.vault_address)
    await ui.safe_edit(
        callback.message, texts.vault_ask_address(network), keyboards.vault_kind_prompt(network=network)
    )
    await callback.answer()


@router.message(StateFilter(AdminForm.vault_address), F.text, ~F.text.startswith("/"))
async def vault_receive_address(
    message: Message, state: FSMContext, is_admin: bool
) -> None:
    """Принять адрес и СРАЗУ проверить его.

    Проверка тем же кодом, что и при добавлении кошелька мерчантом: адрес,
    которого не понимает воркер, в памяти бесполезен, и лучше узнать об этом
    сразу, а не при первом запросе баланса.
    """
    await ui.drop_incoming(message)
    if not is_admin:
        await state.clear()
        return
    data = await state.get_data()
    network = data.get("vault_network")
    if not network:
        await state.clear()
        await ui.say(
            message, t("alert.session_expired"),
            reply_markup=keyboards.back_to_admin(),
        )
        return
    try:
        normalized = await service_vault.normalize_for(network, message.text or "")
    except (service_vault.AdminError, Exception) as exc:  # noqa: BLE001
        # Состояние не сбрасываем: адрес можно прислать другой.
        await ui.say(
            message,
            t("adm.vault.address_rejected", error=texts.esc(str(exc)[:200])),
            reply_markup=keyboards.vault_kind_prompt(network=network),
        )
        return
    await state.update_data(vault_address=normalized)
    await state.set_state(AdminForm.vault_label)
    await ui.say(message, texts.vault_ask_label(network, normalized))


@router.message(StateFilter(AdminForm.vault_label), F.text, ~F.text.startswith("/"))
async def vault_receive_label(
    message: Message, state: FSMContext, session: AsyncSession, is_admin: bool
) -> None:
    await ui.drop_incoming(message)
    if not is_admin:
        await state.clear()
        return
    data = await state.get_data()
    network = data.get("vault_network")
    address = data.get("vault_address")
    if not network or not address:
        await state.clear()
        # Приглашение «Запоминаю адрес…» тоже убираем: сценарий оборван,
        # и оно больше ни к чему не ведёт.
        await ui.finish_scenario(
            message, t("alert.session_expired"),
            reply_markup=keyboards.back_to_admin(),
        )
        return
    label = (message.text or "").strip()[:120]
    try:
        entry = await service_vault.remember_address(
            session,
            network=network,
            address=address,
            label=label,
            # По умолчанию адрес считается нашим: чаще всего добавляют
            # именно адрес приёма своих платежей. Уточнить вид можно
            # следующей правкой, а вот забыть про деньги бизнеса — дороже.
            kind=WatchedKind.OURS,
            admin_id=_admin_id(message),
        )
    except service_vault.AdminError as exc:
        # Сценарий на этом заканчивается (состояние сбрасывается), поэтому
        # приглашение тоже убираем: продолжать его нечем.
        await ui.finish_scenario(
            message, f"⚠️ {texts.esc(str(exc))}",
            reply_markup=keyboards.back_to_admin(),
        )
        await state.clear()
        return
    # Фиксация до подтверждения: см. пояснение в vault_credit.
    await session.commit()
    await state.clear()
    # Экран «Запоминаю адрес…» своё отработал: `finish_scenario` убирает его,
    # иначе он остаётся висеть рядом с сообщением об успехе — два экрана про
    # одно действие, причём верхний предлагает прислать уже принятый адрес.
    # Та же ошибка была в сценарии кошелька и нашлась на живом использовании.
    await ui.finish_scenario(
        message,
        t(
            "adm.vault.remembered",
            title=texts.esc(label or address[:20]),
            address=texts.esc(entry.address_norm),
            note=(
                t("adm.vault.remembered_ours")
                if entry.kind == WatchedKind.OURS
                else t("adm.vault.remembered_other")
            ),
        ),
        reply_markup=keyboards.back_to_admin(),
    )


@router.callback_query(F.data.startswith("admin:vault_card:"))
async def vault_card(
    callback: CallbackQuery,
    session: AsyncSession,
    state: FSMContext,
    is_admin: bool,
    settings: Settings,
) -> None:
    """Карточка адреса: баланс и переводы за последний час.

    Переводы читаются у сети и запоминаются в состоянии диалога: зачисление
    в доход идёт по нажатию кнопки, и перечитывать цепь ради этого незачем.
    """
    if not is_admin or callback.message is None:
        await callback.answer(t("alert.unavailable"), show_alert=True)
        return
    address_id = _id_of(callback.data.rsplit(":", 1)[1])
    rows = await service_vault.list_addresses(session)
    row = next((item for item in rows if item.id == address_id), None)
    if row is None:
        await callback.answer(t("adm.vault.address_not_found"), show_alert=True)
        return
    await callback.answer(t("adm.vault.reading_chain"))

    # Транзакция закрывается до чтения цепи: см. пояснение в show_vault.
    await session.commit()
    with_balance = (await service_vault.read_balances(settings, [row]))[0]
    events, error = await service_vault.read_recent_transfers(settings, with_balance)
    # В состоянии хранится только то, что нужно для зачисления: хеш, индекс
    # и сумма. Целиком события хранить незачем — они крупные.
    await state.update_data(
        vault_events=[
            {
                "tx_hash": event.tx_hash,
                "log_index": event.log_index,
                "amount_raw": event.amount_raw,
                "contract": event.contract,
                "network": event.network,
            }
            for event in events
        ],
        vault_address_id=row.id,
    )
    await ui.safe_edit(
        callback.message,
        texts.vault_card_text(with_balance, events, error),
        keyboards.vault_card(
            address_id=row.id,
            events=events,
            is_ours=row.kind == WatchedKind.OURS.value,
        ),
    )


@router.callback_query(F.data.startswith("admin:vault_credit:"))
async def vault_credit(
    callback: CallbackQuery,
    session: AsyncSession,
    state: FSMContext,
    is_admin: bool,
) -> None:
    """Засчитать пришедший перевод в доход бизнеса."""
    if not is_admin or callback.message is None:
        await callback.answer(t("alert.unavailable"), show_alert=True)
        return
    parts = callback.data.split(":")
    if len(parts) != 5:
        await callback.answer(t("alert.bad_action"))
        return
    _, _, raw_id, raw_prefix, raw_log = parts
    data = await state.get_data()
    stored = data.get("vault_events") or []
    stored_address = data.get("vault_address_id")

    # Сверяем и адрес, и хеш, и номер лога. Индекс в списке не годится:
    # состояние могло смениться, и кнопка из старого сообщения зачислила бы
    # ЧУЖОЙ перевод. Зачисление двигает деньги, поэтому промах недопустим.
    if stored_address is None or str(stored_address) != str(_id_of(raw_id)):
        await callback.answer(t("adm.vault.list_stale"))
        return
    try:
        wanted_log = int(raw_log)
    except ValueError:
        await callback.answer(t("alert.bad_action"))
        return
    event_data = next(
        (
            item
            for item in stored
            if str(item.get("tx_hash", "")).startswith(raw_prefix)
            and int(item.get("log_index", -1)) == wanted_log
        ),
        None,
    )
    if event_data is None:
        await callback.answer(t("adm.vault.transfer_gone"))
        return

    # Зачислять в доход бизнеса можно только на НАШ адрес: пришедшее
    # на адрес мерчанта — не наш доход, и записать его в учёт значило бы
    # посчитать чужие деньги своими.
    address = await service_vault.address_by_id(session, _id_of(raw_id))
    if address is None or address.kind != WatchedKind.OURS.value:
        await callback.answer(t("adm.vault.not_ours"))
        return

    from invora.chains.base import TransferEvent

    event = TransferEvent(
        network=event_data["network"],
        contract=event_data["contract"],
        from_address="",
        to_address="",
        amount_raw=int(event_data["amount_raw"]),
        tx_hash=event_data["tx_hash"],
        log_index=int(event_data["log_index"]),
        block_number=0,
    )
    try:
        entry = await service_vault.credit_transfer(
            session,
            event=event,
            label=event_data["network"],
            admin_id=_admin_id(callback),
        )
    except service_vault.AdminError as exc:
        await callback.answer(str(exc)[: ui.ALERT_LIMIT])
        return
    # Фиксация ДО подтверждения. Иначе оператору сказано «зачислено»,
    # а запись ещё не закреплена: если следом не пройдёт обращение к Telegram
    # или управляемая база закроет соединение, откатится всё, а на экране
    # останется подтверждение, которого нет в учёте.
    await session.commit()
    await callback.answer(t("adm.vault.credited"))
    await ui.say(
        callback.message,
        t(
            "adm.vault.credited_note",
            amount=texts.esc(format_raw(entry.amount_minor, entry.decimals)),
            currency=texts.esc(entry.currency),
        ),
        reply_markup=keyboards.back_to_admin(),
    )


@router.callback_query(F.data.startswith("admin:vault_forget:"))
async def vault_forget(
    callback: CallbackQuery, session: AsyncSession, is_admin: bool
) -> None:
    if not is_admin or callback.message is None:
        await callback.answer(t("alert.unavailable"), show_alert=True)
        return
    address_id = _id_of(callback.data.rsplit(":", 1)[1])
    try:
        entry = await service_vault.forget_address(
            session, address_id=address_id, admin_id=_admin_id(callback)
        )
    except service_vault.AdminError as exc:
        await callback.answer(str(exc)[: ui.ALERT_LIMIT])
        return
    # Фиксация до подтверждения: см. пояснение в vault_credit.
    await session.commit()
    await callback.answer(t("adm.vault.forgotten"))
    await ui.say(
        callback.message,
        t(
            "adm.vault.forgotten_note",
            address=texts.esc(entry.address_norm[:28]),
        ),
        reply_markup=keyboards.back_to_admin(),
    )


async def _unmatched_row(session: AsyncSession, transfer_id: int):
    """Одна строка списка несопоставленных по её номеру."""
    return await service.unmatched_row(session, transfer_id)


async def _render_invoices(message: Message, session: AsyncSession, page: int) -> None:
    per_page = 8
    rows, total = await service.invoice_page(session, page=page, per_page=per_page)
    pages = max(1, (total + per_page - 1) // per_page)
    page = min(page, pages - 1)
    await ui.safe_edit(
        message,
        texts.invoices_text(rows, page=page, total=total, pages=pages),
        keyboards.invoices_list(rows, page=page, pages=pages),
    )


async def _render_unmatched(message: Message, session: AsyncSession, page: int) -> None:
    per_page = 8
    rows, total = await service.unmatched_page(session, page=page, per_page=per_page)
    pages = max(1, (total + per_page - 1) // per_page)
    page = min(page, pages - 1)
    await ui.safe_edit(
        message,
        texts.unmatched_text(rows, page=page, total=total, pages=pages),
        keyboards.unmatched_list(rows, page=page, pages=pages),
    )


async def _render_menu(message: Message, session: AsyncSession) -> None:
    """Экран сводки для КОМАНДЫ: правит прошлый экран, иначе отправляет новый.

    Именно `show_screen`, а не `safe_edit`: править присланное человеком
    сообщение нельзя, и попытка привела бы к ошибке Telegram, а следом —
    к лишнему сообщению в переписке. Найдено тестом.
    """
    summary = await service.service_summary(session)
    # Счётчик считается отдельно от сводки: он нужен подписи кнопки, и его
    # отсутствие не должно мешать сводке рисоваться.
    pending_total = await service.pending_count(session)
    await ui.show_screen(
        message,
        texts.admin_menu_text(summary),
        keyboards.admin_menu(
            has_merchants=summary.merchants_total > 0,
            pending_total=pending_total,
        ),
    )


@router.callback_query(F.data.startswith("admin:credit:"))
async def credit_package(
    callback: CallbackQuery, session: AsyncSession, is_admin: bool
) -> None:
    """Начислить пакет мерчанту: сначала выбор пакета, потом начисление.

    Кнопка «Начислить пакет» существовала, а обработчика для её callback
    не было: нажатие крутило индикатор и не делало ничего — ни начисления,
    ни сообщения. Проверено на живом использовании.

    Сумма берётся из тарифа: вводить её руками значило бы допускать
    расхождение между тем, что показано в боте, и тем, что начислено.
    """
    if not is_admin or callback.message is None or callback.data is None:
        await callback.answer(t("alert.unavailable"), show_alert=True)
        return

    from invora.core.tariffs import find_package, format_price

    parts = callback.data.split(":")
    merchant_id = _id_of(parts[2]) if len(parts) > 2 else 0
    merchant = await session.get(Merchant, merchant_id)
    if merchant is None:
        await ui.alert(callback, t("adm.merchant.not_found"))
        return

    if len(parts) == 3:
        # Первый шаг: какой пакет. Без него сумму пришлось бы угадывать.
        await ui.safe_edit(
            callback.message,
            t("adm.package.choose", title=texts.esc(merchant.title)),
            keyboards.package_choice(merchant.id),
        )
        await callback.answer()
        return

    package = find_package(parts[3])
    if package is None:
        await ui.alert(callback, t("adm.package.not_found"))
        return

    await service.credit_package(
        session,
        merchant,
        amount_minor=package.price_minor,
        # Название пакета берётся из каталога, а не из тарифа: в английском
        # пульте русское «Старт» в записи журнала выглядело бы недоделкой.
        description=t(
            "adm.package.movement",
            title=package_title(package.id, package.title),
            invoices=package.invoices,
        ),
        admin_id=callback.from_user.id if callback.from_user else 0,
    )
    await ui.safe_edit(
        callback.message,
        t(
            "adm.package.credited_note",
            title=texts.esc(package_title(package.id, package.title)),
            price=format_price(package.price_minor),
            merchant=texts.esc(merchant.title),
        ),
        # Возврат — в карточку мерчанта, а не «куда-нибудь»: начисление может
        # понадобиться повторить другим пакетом, и это ровно тот экран, с
        # которого пришло нажатие. Здесь стояло обращение к клавиатуре,
        # которой в пульте нет вовсе: начисление проходило, а экран падал
        # с AttributeError — то есть кнопка «не работала» уже после успеха.
        keyboards.merchant_card(
            merchant_id=merchant.id,
            is_active=merchant.status is MerchantStatus.ACTIVE,
            page=0,
        ),
    )
    await callback.answer(t("adm.package.credited"))


async def _render_pending(message: Message, session: AsyncSession, page: int) -> None:
    """Экран очереди заявок. Номер страницы приходит из callback, поэтому
    ограничивается по фактическому числу страниц, как и в других списках."""
    per_page = service.PENDING_PER_PAGE
    rows, total = await service.pending_page(session, page=page, per_page=per_page)
    pages = max(1, (total + per_page - 1) // per_page)
    page = min(page, pages - 1)
    await ui.safe_edit(
        message,
        texts.pending_text(rows, page=page, total=total, pages=pages),
        keyboards.pending_list(rows, page=page, pages=pages),
    )


async def _render_merchants(message: Message, session: AsyncSession, page: int) -> None:
    total = await service.merchant_count(session)
    per_page = service.MERCHANTS_PER_PAGE
    pages = max(1, (total + per_page - 1) // per_page)
    page = min(page, pages - 1)
    rows = await service.merchant_page(session, page=page, per_page=per_page)
    await ui.safe_edit(
        message,
        texts.merchants_text(rows, page=page, total=total, pages=pages),
        keyboards.merchants_list(rows, page=page, pages=pages),
    )


def _enabled_networks(settings: Settings) -> set[str]:
    """Какие сети вообще включены в конфигурации.

    Показывается отдельно от курсоров: сеть может быть включена, но ещё
    не читаться — тогда «курсора нет» это не поломка, а первый запуск.
    """
    enabled = set()
    if settings.tron_rpc_urls:
        enabled.add("tron")
    if settings.bsc_rpc_urls:
        enabled.add("bsc")
    if settings.ton_api_url:
        enabled.add("ton")
    if settings.solana_rpc_urls:
        enabled.add("solana")
    return enabled


async def _notify_merchant(
    bot, merchant: Merchant, key: str, *, reply_markup=None, **values: object
) -> None:
    """Сообщить мерчанту решение по его заявке.

    Язык берётся у МЕРЧАНТА, а не у владельца сервиса: это сообщение читает
    человек в своём интерфейсе, и русский текст в английском боте он поймёт
    не лучше, чем мы — причину отказа на незнакомом языке.

    Ошибку отправки не пробрасываем. Мерчант мог заблокировать бота, а решение
    уже принято и записано; откатывать его из-за недоступного чата нельзя.
    Причина остаётся в журнале, и это то, по чему потом разбирают случай.
    """
    if bot is None:
        logger.warning("уведомление мерчанту %s не отправлено: нет бота", merchant.id)
        return
    with language(recipient(merchant.language)):
        text = t(key, **values)
    try:
        await bot.send_message(
            merchant.telegram_id, text, reply_markup=reply_markup
        )
    except Exception as exc:  # noqa: BLE001 — уведомление не отменяет решение
        logger.warning(
            "мерчанту %s не отправлено уведомление по заявке: %s", merchant.id, exc
        )


def _admin_id(target) -> int:  # noqa: ANN001 — сообщение или нажатие
    user = getattr(target, "from_user", None)
    return user.id if user else 0
