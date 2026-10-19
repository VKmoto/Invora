"""Настройка вебхука: URL, секрет подписи и повтор проваленных доставок."""

from __future__ import annotations

import logging

from aiogram import F, Router
from aiogram.filters import StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message
from sqlalchemy.ext.asyncio import AsyncSession

from invora.bot import keyboards, texts, ui
from invora.i18n import t
from invora.bot.states import WebhookForm
from invora.core.security import SecretBox, SecurityError
from invora.db.models import DeliveryStatus, Merchant
from invora.services.merchants import (
    MerchantError,
    get_webhook_secret,
    rotate_webhook_secret,
    set_webhook,
)
from invora.services.webhooks import (
    WebhookError,
    count_deliveries,
    list_deliveries,
    requeue_delivery,
)

router = Router(name="webhook")

#: Сколько проваленных доставок показывать. Больше — уже не кнопки, а список.
FAILED_PREVIEW = 5

logger = logging.getLogger(__name__)


async def _failed_deliveries(session: AsyncSession, merchant: Merchant):
    if not merchant.webhook_url:
        return []
    return await list_deliveries(
        session, merchant, limit=FAILED_PREVIEW, status=DeliveryStatus.FAILED
    )


async def _render(
    callback: CallbackQuery,
    session: AsyncSession,
    merchant: Merchant,
    *,
    secret: str | None = None,
    broken: bool = False,
) -> None:
    failed = await _failed_deliveries(session, merchant)
    # Доставленные показываются вместе с провалами: мерчант должен видеть,
    # что уведомления вообще доходят, а не только то, что что-то не дошло.
    delivered = await count_deliveries(
        session, merchant, status=DeliveryStatus.DELIVERED
    )
    if callback.message is not None:
        await ui.safe_edit(
            callback.message,
            texts.webhook_text(
                merchant,
                secret=None,
                delivered=delivered,
                failed=len(failed),
                broken=broken,
            ),
            keyboards.webhook_menu(merchant, failed),
        )
        if secret:
            # ЕДИНСТВЕННОЕ намеренное исключение из правила «служебные
            # сообщения исчезают»: секрет показывается один раз, и его нужно
            # успеть скопировать в свой бот. Поэтому он остаётся в переписке —
            # но человеку сказано, что делать дальше, и что показать его
            # повторно нельзя.
            await ui.drop_transient(callback.message.bot, callback.message.chat.id)
            await callback.message.answer(texts.webhook_text(merchant, secret=secret))


@router.callback_query(F.data == "menu:webhook")
async def show_webhook(
    callback: CallbackQuery,
    session: AsyncSession,
    merchant: Merchant,
    state: FSMContext,
) -> None:
    await state.clear()
    await _render(callback, session, merchant)
    await callback.answer()


@router.callback_query(F.data == "hook:set")
async def ask_url(callback: CallbackQuery, state: FSMContext) -> None:
    await state.set_state(WebhookForm.url)
    if callback.message is not None:
        await ui.safe_edit(callback.message, t("hook.prompt"), keyboards.cancel_only())
    await callback.answer()


@router.message(StateFilter(WebhookForm.url), F.text, ~F.text.startswith("/"))
async def receive_url(
    message: Message,
    state: FSMContext,
    session: AsyncSession,
    merchant: Merchant,
    secret_box: SecretBox,
) -> None:
    # Присланный URL — часть сценария: после разбора он в переписке не нужен.
    await ui.drop_incoming(message)
    try:
        setup = await set_webhook(
            session, merchant, url=message.text or "", secret_box=secret_box
        )
    except MerchantError as exc:
        await ui.say(
            message,
            texts.error_text(str(exc)) + t("hook.retry"),
            reply_markup=keyboards.cancel_only(),
        )
        return

    await state.clear()
    # Приглашение «пришлите URL» было экраном: убираем его и показываем итог,
    # иначе оно висело бы рядом и предлагало уже сделанное.
    await ui.finish_scenario(
        message,
        texts.webhook_text(merchant, secret=setup.secret if setup else None),
        reply_markup=keyboards.webhook_menu(merchant),
    )


@router.callback_query(F.data == "hook:rotate")
async def rotate(
    callback: CallbackQuery,
    session: AsyncSession,
    merchant: Merchant,
    secret_box: SecretBox,
) -> None:
    secret = await rotate_webhook_secret(session, merchant, secret_box=secret_box)
    await _render(callback, session, merchant, secret=secret)
    await callback.answer(t("hook.rotated"))


@router.callback_query(F.data == "hook:show")
async def show_secret(
    callback: CallbackQuery,
    session: AsyncSession,
    merchant: Merchant,
    secret_box: SecretBox,
) -> None:
    """Показать действующий секрет владельцу.

    Доступ уже подтверждён Telegram ID, а секрет нужен для проверки подписи.
    В API он не отдаётся и в логах не появляется.

    ОТДЕЛЬНАЯ ВЕТКА НА НЕРАСШИФРОВЫВАЕМЫЙ СЕКРЕТ. Секрет лежит в базе
    зашифрованным ключом из настройки. Если настройку сменили или потеряли
    (а при переразвёртывании без явной переменной ключ генерируется заново),
    расшифровка падает — и раньше это выходило наружу как «внутренняя ошибка,
    попробуйте ещё раз». Владелец видел бесполезный текст и не знал, что
    секрет больше не прочитать и его надо перевыпустить.

    Теперь причина попадает И НА ЭКРАН, а не только во всплывающий ответ:
    ответ исчезает через пару секунд, а сломанный вебхук остаётся — и пока
    секрет не сменён, события не доставляются вовсе (подписывать их нечем).
    На экране рядом с секретом стоит предупреждение и объяснение, кнопка
    «Сменить секрет» — там же (см. `keyboards.webhook_menu`).
    """
    try:
        secret = await get_webhook_secret(merchant, secret_box=secret_box)
    except SecurityError:
        logger.warning(
            "секрет вебхука мерчанта %s не расшифровывается: ключ шифрования "
            "не тот, что при создании (менялся ли ключ при перезапуске?)",
            merchant.id,
        )
        await _render(callback, session, merchant, broken=True)
        await ui.alert(callback, t("hook.secret_broken_alert"))
        return
    if secret is None:
        await ui.alert(callback, t("hook.secret_missing_alert"))
        return
    await _render(callback, session, merchant, secret=secret)
    await callback.answer()


@router.callback_query(F.data == "hook:clear")
async def clear(
    callback: CallbackQuery,
    session: AsyncSession,
    merchant: Merchant,
    secret_box: SecretBox,
) -> None:
    await set_webhook(session, merchant, url=None, secret_box=secret_box)
    await _render(callback, session, merchant)
    await callback.answer(t("hook.disabled"))


@router.callback_query(F.data.startswith("hook:resend:"))
async def resend(
    callback: CallbackQuery, session: AsyncSession, merchant: Merchant
) -> None:
    """Повторить проваленную доставку.

    Без этой кнопки владелец бота узнал бы о сломанном вебхуке, но сделать
    ничего не смог: идемпотентность не даёт поставить событие заново.
    """
    try:
        delivery_id = int(callback.data.rsplit(":", 1)[1])
    except (ValueError, IndexError):
        await ui.alert(callback, t("alert.bad_delivery"))
        return

    try:
        await requeue_delivery(session, merchant, delivery_id)
    except WebhookError as exc:
        await ui.alert(callback, str(exc))
        return

    await _render(callback, session, merchant)
    await callback.answer(t("hook.requeued"))
