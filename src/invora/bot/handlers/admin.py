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
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message
from sqlalchemy.ext.asyncio import AsyncSession

from invora.bot import admin_keyboards as keyboards
from invora.bot import admin_texts as texts
from invora.bot import ui
from invora.core.config import Settings
from invora.db.models import Merchant, MerchantStatus
from invora.services import admin as service

logger = logging.getLogger(__name__)

router = Router(name="invora-admin")

#: Номер страницы зашит в callback_data, поэтому приходит извне и может быть
#: любым. Ограничение сверху — чтобы «admin:merchants:999999» не заставлял
#: базу считать offset на миллионы строк.
MAX_PAGE = 10_000


def _page_of(value: str) -> int:
    try:
        return max(0, min(int(value), MAX_PAGE))
    except (TypeError, ValueError):
        return 0


@router.message(Command("admin"))
async def cmd_admin(
    message: Message, session: AsyncSession, is_admin: bool, merchant: Merchant
) -> None:
    if not is_admin:
        # Молчание, а не отказ: «нельзя» само сообщает, что дверь есть.
        logger.warning("не-владелец %s попытался открыть пульт", merchant.telegram_id)
        return
    await ui.drop_incoming(message)
    await _render_menu(message, session)


@router.callback_query(F.data == "admin:main")
async def show_menu(
    callback: CallbackQuery, session: AsyncSession, is_admin: bool
) -> None:
    if not is_admin or callback.message is None:
        await callback.answer("Недоступно", show_alert=True)
        return
    await _render_menu(callback.message, session)
    await callback.answer()


@router.callback_query(F.data == "admin:networks")
async def show_networks(
    callback: CallbackQuery, session: AsyncSession, is_admin: bool, settings: Settings
) -> None:
    if not is_admin or callback.message is None:
        await callback.answer("Недоступно", show_alert=True)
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
        await callback.answer("Недоступно", show_alert=True)
        return
    await callback.answer("Опрашиваю сети…")
    states = await service.network_states(session)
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
        await callback.answer("Недоступно", show_alert=True)
        return
    page = _page_of(callback.data.rsplit(":", 1)[1])
    await _render_merchants(callback.message, session, page)
    await callback.answer()


@router.callback_query(F.data.startswith("admin:merchant:"))
async def show_merchant(
    callback: CallbackQuery, session: AsyncSession, is_admin: bool
) -> None:
    if not is_admin or callback.message is None:
        await callback.answer("Недоступно", show_alert=True)
        return
    merchant_id = _page_of(callback.data.rsplit(":", 1)[1])
    card = await service.merchant_card(session, merchant_id)
    if card is None:
        await callback.answer("Мерчант не найден", show_alert=True)
        return
    is_active = card.merchant.status is MerchantStatus.ACTIVE
    await ui.safe_edit(
        callback.message,
        texts.merchant_card_text(card),
        keyboards.merchant_card(merchant_id=merchant_id, is_active=is_active, page=0),
    )
    await callback.answer()


@router.callback_query(F.data.startswith("admin:suspend:") | F.data.startswith("admin:resume:"))
async def ask_status_change(
    callback: CallbackQuery, session: AsyncSession, is_admin: bool
) -> None:
    """Показать, ЧТО произойдёт, и попросить подтверждение."""
    if not is_admin or callback.message is None:
        await callback.answer("Недоступно", show_alert=True)
        return
    parts = callback.data.split(":")
    if len(parts) != 3:
        await callback.answer("Некорректное действие")
        return
    _, action, raw_id = parts
    target = MerchantStatus.SUSPENDED if action == "suspend" else MerchantStatus.ACTIVE
    card = await service.merchant_card(session, _page_of(raw_id))
    if card is None:
        await callback.answer("Мерчант не найден", show_alert=True)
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
        await callback.answer("Недоступно", show_alert=True)
        return
    parts = callback.data.split(":")
    if len(parts) != 5:
        await callback.answer("Некорректное действие")
        return
    _, _, raw_status, raw_id, _page = parts
    merchant_id = _page_of(raw_id)
    target = (
        MerchantStatus.SUSPENDED if raw_status == "suspended" else MerchantStatus.ACTIVE
    )
    card = await service.merchant_card(session, merchant_id)
    if card is None:
        await callback.answer("Мерчант не найден", show_alert=True)
        return

    actor = _admin_id(callback)
    await service.set_merchant_status(
        session, card.merchant, target, admin_id=actor, reason="через пульт"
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
    await callback.answer("Готово")


@router.callback_query(F.data == "admin:journal")
async def show_journal(
    callback: CallbackQuery, session: AsyncSession, is_admin: bool
) -> None:
    if not is_admin or callback.message is None:
        await callback.answer("Недоступно", show_alert=True)
        return
    actions = await service.recent_actions(session, limit=texts.ACTIONS_ON_SCREEN)
    await ui.safe_edit(
        callback.message, texts.journal_text(actions), keyboards.back_to_admin()
    )
    await callback.answer()


async def _render_menu(message: Message, session: AsyncSession) -> None:
    """Экран сводки для КОМАНДЫ: правит прошлый экран, иначе отправляет новый.

    Именно `show_screen`, а не `safe_edit`: править присланное человеком
    сообщение нельзя, и попытка привела бы к ошибке Telegram, а следом —
    к лишнему сообщению в переписке. Найдено тестом.
    """
    summary = await service.service_summary(session)
    await ui.show_screen(
        message,
        texts.admin_menu_text(summary),
        keyboards.admin_menu(has_merchants=summary.merchants_total > 0),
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


def _admin_id(callback: CallbackQuery) -> int:
    return callback.from_user.id if callback.from_user else 0
