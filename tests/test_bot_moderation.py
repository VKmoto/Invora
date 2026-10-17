"""Очередь модерации мерчантов: счётчик, экран заявок, одобрение и отказ.

Проверяется то, ошибка в чём дороже всего:

  * **решение доходит до человека.** Заявка без уведомления — это мерчант,
    который не знает, что доступ уже открыт (или что он закрыт навсегда);
  * **причина обязательна.** Отказ без причины необъясним: человек не понимает,
    что исправить, а журнал — почему доступ закрыли;
  * **журнал.** «Кто одобрил и кто отклонил» иначе восстанавливать неоткуда;
  * **просроченная кнопка.** Нажатие из старого сообщения не должно менять
    состояние того, кого уже разобрали.

Заглушки Telegram — из `tests/bot_fakes.py`, база — фикстура `session`.
"""

from __future__ import annotations

import pytest
from sqlalchemy import select

from invora.bot import admin_keyboards, admin_texts
from invora.bot.handlers import admin
from invora.bot.states import AdminForm
from invora.db.models import AuditLog, Merchant, MerchantStatus, utcnow
from invora.services import admin as service
from tests.bot_fakes import (
    FakeCallbackQuery,
    FakeMessage,
    FakeState,
    callback_data_of,
)

ADMIN_ID = 777
OTHER_ID = 555

#: Заявка, которую разбирают в тестах: название приходит от человека,
#: поэтому в образце есть и кириллица, и обычные для названий знаки.
TITLE = "Бот «Ромашка»"


async def seed_merchant(
    session,
    *,
    telegram_id: int = OTHER_ID,
    title: str = TITLE,
    status: MerchantStatus = MerchantStatus.PENDING,
) -> Merchant:
    """Мерчант в нужном состоянии: по умолчанию — свежая заявка."""
    merchant = Merchant(telegram_id=telegram_id, title=title, status=status)
    session.add(merchant)
    await session.flush()
    return merchant


async def journal(session) -> list[AuditLog]:
    return list((await session.execute(select(AuditLog))).scalars().all())


def unreachable(bot) -> None:  # noqa: ANN001 — заглушка бота
    """Сделать чат мерчанта недоступным.

    Именно так выглядит живая ситуация: мерчант заблокировал бота или ни разу
    ему не писал, и Telegram отказывает в отправке. Решение владельца от этого
    меняться не должно.
    """

    async def refuse(chat_id, text, **kwargs):  # noqa: ANN001, ANN202
        raise RuntimeError("Forbidden: bot was blocked by the user")

    bot.send_message = refuse


class TestMenuCounter:
    """Кнопка очереди в меню пульта: счётчик виден до входа в раздел."""

    def test_counter_is_shown_in_the_button(self) -> None:
        markup = admin_keyboards.admin_menu(pending_total=3)

        labels = [
            button.text
            for row in markup.inline_keyboard
            for button in row
        ]
        assert any("Заявки (3)" in label for label in labels), labels
        assert "admin:pending:0" in callback_data_of(markup)

    def test_zero_is_shown_too(self) -> None:
        """«Заявки (0)» честнее пустой подписи: счётчик есть, он просто нулевой."""
        markup = admin_keyboards.admin_menu()
        labels = [button.text for row in markup.inline_keyboard for button in row]
        assert any("Заявки (0)" in label for label in labels), labels

    async def test_menu_counts_only_pending(self, session) -> None:
        """Счётчик считает заявки, а не всех мерчантов."""
        await seed_merchant(session, telegram_id=OTHER_ID)
        await seed_merchant(
            session, telegram_id=OTHER_ID + 1, status=MerchantStatus.ACTIVE
        )

        assert await service.pending_count(session) == 1


class TestQueueScreen:
    """Экран заявок: кто ждёт решения и что с ним можно сделать."""

    async def test_pending_merchant_is_listed(self, session) -> None:
        merchant = await seed_merchant(session)
        message = FakeMessage()

        await admin.show_pending(
            FakeCallbackQuery(data="admin:pending:0", message=message),
            session,
            FakeState(),
            True,
        )

        text = message.last_edit.text
        assert f"#{merchant.id}" in text
        assert str(merchant.telegram_id) in text
        assert "Ромашка" in text
        # Дата создания — часть строки заявки: по ней видно, сколько человек ждёт.
        assert "заявка создана" in text

    async def test_buttons_offer_both_actions(self, session) -> None:
        merchant = await seed_merchant(session)
        message = FakeMessage()

        await admin.show_pending(
            FakeCallbackQuery(data="admin:pending:0", message=message),
            session,
            FakeState(),
            True,
        )

        produced = callback_data_of(message.last_edit.markup)
        assert f"admin:approve:{merchant.id}" in produced
        assert f"admin:reject:{merchant.id}" in produced
        labels = str(message.last_edit.markup)
        assert "Одобрить" in labels and "Отклонить" in labels

    async def test_empty_queue_says_there_are_no_requests(self, session) -> None:
        message = FakeMessage()

        await admin.show_pending(
            FakeCallbackQuery(data="admin:pending:0", message=message),
            session,
            FakeState(),
            True,
        )

        assert "Заявок нет" in message.last_edit.text

    async def test_only_pending_merchants_are_shown(self, session) -> None:
        """В очереди нет тех, кого уже разобрали: иначе она не кончается."""
        await seed_merchant(session, telegram_id=OTHER_ID, status=MerchantStatus.ACTIVE)
        await seed_merchant(
            session, telegram_id=OTHER_ID + 1, title="Ждёт", status=MerchantStatus.PENDING
        )
        message = FakeMessage()

        await admin.show_pending(
            FakeCallbackQuery(data="admin:pending:0", message=message),
            session,
            FakeState(),
            True,
        )

        assert "Ждёт" in message.last_edit.text
        assert "Ромашка" not in message.last_edit.text

    async def test_outsider_gets_nothing(self, session) -> None:
        """Пульт закрыт списком владельцев, и очередь — тоже пульт."""
        await seed_merchant(session)
        callback = FakeCallbackQuery(data="admin:pending:0", message=FakeMessage())

        await admin.show_pending(callback, session, FakeState(), False)

        assert callback.message.edits == []
        assert callback.last_answer[1] is True, "постороннему не отказали"


class TestApprove:
    """Одобрение: PENDING→ACTIVE, уведомление и запись в журнал."""

    async def test_approval_opens_access_and_notifies_the_merchant(self, session) -> None:
        merchant = await seed_merchant(session)
        callback = FakeCallbackQuery(
            data=f"admin:approve:{merchant.id}", message=FakeMessage(), user_id=ADMIN_ID
        )

        await admin.approve_pending(callback, session, True)

        assert merchant.status is MerchantStatus.ACTIVE
        sent = callback.message.bot.sent
        assert sent, "мерчант не узнал, что его одобрили"
        assert sent[-1].chat.id == merchant.telegram_id
        assert "одобрена" in sent[-1].text.lower()

    async def test_approval_is_written_to_the_journal(self, session) -> None:
        merchant = await seed_merchant(session)
        callback = FakeCallbackQuery(
            data=f"admin:approve:{merchant.id}", message=FakeMessage(), user_id=ADMIN_ID
        )

        await admin.approve_pending(callback, session, True)

        actions = await journal(session)
        entry = next(item for item in actions if item.merchant_id == merchant.id)
        assert entry.action == "merchant.active"
        assert entry.actor == f"admin:{ADMIN_ID}"

    async def test_queue_is_shown_again(self, session) -> None:
        """После решения владелец остаётся в очереди, а не улетает в сводку."""
        merchant = await seed_merchant(session)
        message = FakeMessage()
        callback = FakeCallbackQuery(
            data=f"admin:approve:{merchant.id}", message=message, user_id=ADMIN_ID
        )

        await admin.approve_pending(callback, session, True)

        assert "Заявок нет" in message.last_edit.text
        assert callback.last_answer[0] == "Одобрено"

    async def test_stale_button_does_not_revive_a_suspended_merchant(self, session) -> None:
        """Кнопка из старого сообщения не отменяет свежее решение.

        Иначе просроченное нажатие «Одобрить» вернуло бы доступ тому, кого
        только что приостановили за нарушение.
        """
        merchant = await seed_merchant(session, status=MerchantStatus.SUSPENDED)
        callback = FakeCallbackQuery(
            data=f"admin:approve:{merchant.id}", message=FakeMessage(), user_id=ADMIN_ID
        )

        await admin.approve_pending(callback, session, True)

        assert merchant.status is MerchantStatus.SUSPENDED
        assert callback.last_answer[1] is True, "о причине отказа не сказали"

    async def test_unknown_request_is_reported(self, session) -> None:
        callback = FakeCallbackQuery(data="admin:approve:424242", message=FakeMessage())

        await admin.approve_pending(callback, session, True)

        assert callback.last_answer[1] is True
        assert "не найдена" in (callback.last_answer[0] or "")

    async def test_outsider_cannot_approve(self, session) -> None:
        merchant = await seed_merchant(session)
        callback = FakeCallbackQuery(
            data=f"admin:approve:{merchant.id}", message=FakeMessage()
        )

        await admin.approve_pending(callback, session, False)

        assert merchant.status is MerchantStatus.PENDING
        assert callback.last_answer[1] is True


class TestReject:
    """Отказ: сначала причина, потом SUSPENDED и уведомление с причиной."""

    async def test_first_press_only_asks_for_the_reason(self, session) -> None:
        merchant = await seed_merchant(session)
        state = FakeState()
        callback = FakeCallbackQuery(
            data=f"admin:reject:{merchant.id}", message=FakeMessage(), user_id=ADMIN_ID
        )

        await admin.ask_reject_reason(callback, session, state, True)

        assert merchant.status is MerchantStatus.PENDING, "отклонили без причины"
        assert state.state == AdminForm.reject_reason
        assert state.data["admin_merchant_id"] == merchant.id
        assert "причину" in callback.message.last_edit.text
        # Отмена возвращает в очередь, а не в сводку: заявки разбирают подряд.
        assert "admin:pending:0" in callback_data_of(callback.message.last_edit.markup)

    async def test_reason_rejects_and_notifies_with_it(self, session) -> None:
        """Отказ ставит состояние «отклонён», а не «приостановлен».

        Разница не терминологическая: отклонённому разрешено исправить заявку
        и отправить её заново, приостановленному — нет. Поэтому состояние
        проверяется здесь, а не «где-нибудь потом»: перепутать их значило бы
        либо отнять у человека возможность исправиться, либо пустить на паузу
        того, кого остановил владелец.
        """
        merchant = await seed_merchant(session)
        # Заявка заполнена — значит, кнопка в отказе ведёт к ней, а не к пустой
        # форме: исправляют то, что уже написано.
        merchant.application_what = "доступ к каналу"
        merchant.application_link = "@signal_bot"
        merchant.application_flow = "платёж → ссылка на месяц"
        await session.flush()
        state = FakeState()
        state.state = AdminForm.reject_reason
        state.data["admin_merchant_id"] = merchant.id
        message = FakeMessage(text="фейковые платёжные ссылки", user_id=ADMIN_ID)

        await admin.receive_reject_reason(message, state, session, True)

        assert merchant.status is MerchantStatus.REJECTED
        assert merchant.application_reject_reason == "фейковые платёжные ссылки"
        sent = message.bot.sent
        assert sent, "мерчант не узнал причину отказа"
        assert sent[-1].chat.id == merchant.telegram_id
        assert "фейковые платёжные ссылки" in sent[-1].text
        # Кнопка «исправить» — часть ответа: причина без пути к исправлению
        # оставляет человека ни с чем.
        assert "app:show" in callback_data_of(sent[-1].reply_markup)
        assert state.state is None, "сценарий не закрыт"

    async def test_reason_is_written_to_the_journal(self, session) -> None:
        merchant = await seed_merchant(session)
        state = FakeState()
        state.state = AdminForm.reject_reason
        state.data["admin_merchant_id"] = merchant.id
        message = FakeMessage(text="нет документов", user_id=ADMIN_ID)

        await admin.receive_reject_reason(message, state, session, True)

        entry = next(
            item for item in await journal(session) if item.merchant_id == merchant.id
        )
        assert entry.action == "merchant.rejected"
        assert entry.actor == f"admin:{ADMIN_ID}"
        assert "нет документов" in (entry.meta or {}).get("details", "")

    async def test_queue_is_shown_again_with_a_confirmation(self, session) -> None:
        """Вернулись в очередь и видно, что отказ действительно произошёл."""
        merchant = await seed_merchant(session)
        # Вторая заявка остаётся: именно по ней видно, что экран — это очередь,
        # а не пустая страница с единственной кнопкой «Пульт».
        remaining = await seed_merchant(
            session, telegram_id=OTHER_ID + 1, title="Второй"
        )
        state = FakeState()
        state.state = AdminForm.reject_reason
        state.data["admin_merchant_id"] = merchant.id
        message = FakeMessage(text="нарушение правил", user_id=ADMIN_ID)

        await admin.receive_reject_reason(message, state, session, True)

        text = message.last_sent.text
        assert f"#{merchant.id}" in text
        assert "отклонена" in text
        assert "Второй" in text, "очередь не показана"
        produced = callback_data_of(message.last_sent.markup)
        assert f"admin:approve:{remaining.id}" in produced
        assert f"admin:reject:{remaining.id}" in produced

    @pytest.mark.parametrize("raw", ["", "   ", "\n\t "])
    async def test_empty_reason_is_refused(self, session, raw: str) -> None:
        """Пробелы и переводы строк — не причина: отказ без объяснения недопустим."""
        merchant = await seed_merchant(session)
        state = FakeState()
        state.state = AdminForm.reject_reason
        state.data["admin_merchant_id"] = merchant.id
        message = FakeMessage(text=raw, user_id=ADMIN_ID)

        await admin.receive_reject_reason(message, state, session, True)

        assert merchant.status is MerchantStatus.PENDING
        assert state.clear_calls == 0, "состояние сброшено, причину придётся начинать заново"
        assert "Причина не может быть пустой" in message.last_sent.text
        assert message.bot.sent == [], "мерчанту отправили отказ без причины"

    async def test_last_request_leaves_an_empty_queue_with_the_confirmation(
        self, session
    ) -> None:
        """Отклонили последнюю заявку — экран говорит и про отказ, и про пустоту.

        Без подтверждения отправленный текст причины выглядел бы как «ничего
        не произошло»: новых заявок нет, а сообщение исчезло из переписки.
        """
        merchant = await seed_merchant(session)
        state = FakeState()
        state.state = AdminForm.reject_reason
        state.data["admin_merchant_id"] = merchant.id
        message = FakeMessage(text="нарушение правил", user_id=ADMIN_ID)

        await admin.receive_reject_reason(message, state, session, True)

        text = message.last_sent.text
        assert "отклонена" in text
        assert "Заявок нет" in text

    async def test_reason_is_escaped_in_the_notification(self, session) -> None:
        """Причина пишется человеком и попадает в HTML-сообщение.

        Неэкранированная разметка сломает сообщение целиком, а в худшем случае
        позволит вставить чужую ссылку от имени сервиса.
        """
        merchant = await seed_merchant(session)
        state = FakeState()
        state.state = AdminForm.reject_reason
        state.data["admin_merchant_id"] = merchant.id
        message = FakeMessage(text="<b>спам</b> & <script>", user_id=ADMIN_ID)

        await admin.receive_reject_reason(message, state, session, True)

        text = message.bot.sent[-1].text
        assert "<b>спам</b>" not in text
        assert "&lt;b&gt;спам&lt;/b&gt;" in text

    async def test_reason_without_the_request_is_reported(self, session) -> None:
        """Состояние могло пережить перезапуск: номер заявки потерян."""
        state = FakeState()
        state.state = AdminForm.reject_reason
        message = FakeMessage(text="причина", user_id=ADMIN_ID)

        await admin.receive_reject_reason(message, state, session, True)

        assert "Сессия устарела" in message.last_sent.text
        assert state.state is None

    async def test_outsider_cannot_reject(self, session) -> None:
        merchant = await seed_merchant(session)
        state = FakeState()
        state.state = AdminForm.reject_reason
        state.data["admin_merchant_id"] = merchant.id
        message = FakeMessage(text="причина", user_id=OTHER_ID)

        await admin.receive_reject_reason(message, state, session, False)

        assert merchant.status is MerchantStatus.PENDING
        assert message.bot.sent == [], "постороннему отправили сообщение"


class TestUnreachableMerchant:
    """Недоступный чат мерчанта не отменяет решение владельца.

    Мерчант мог заблокировать бота или ни разу ему не написать. Если отправка
    уведомления срывает действие, то одобрение «не срабатывает» без всякого
    объяснения на экране, а отказ откатывается: доступ остаётся закрытым,
    и в журнале ничего нет. Поэтому статус меняется всегда, уведомление —
    по возможности, а неудача остаётся в журнале сервиса.
    """

    async def test_approval_survives_a_blocked_chat(self, session, caplog) -> None:
        import logging

        merchant = await seed_merchant(session)
        callback = FakeCallbackQuery(
            data=f"admin:approve:{merchant.id}", message=FakeMessage(), user_id=ADMIN_ID
        )
        unreachable(callback.bot)

        with caplog.at_level(logging.WARNING):
            await admin.approve_pending(callback, session, True)

        assert merchant.status is MerchantStatus.ACTIVE
        entry = next(
            item for item in await journal(session) if item.merchant_id == merchant.id
        )
        assert entry.action == "merchant.active"
        assert "не отправлено уведомление" in caplog.text

    async def test_rejection_survives_a_blocked_chat(self, session, caplog) -> None:
        import logging

        merchant = await seed_merchant(session)
        state = FakeState()
        state.state = AdminForm.reject_reason
        state.data["admin_merchant_id"] = merchant.id
        message = FakeMessage(text="нарушение правил", user_id=ADMIN_ID)
        unreachable(message.bot)

        with caplog.at_level(logging.WARNING):
            await admin.receive_reject_reason(message, state, session, True)

        assert merchant.status is MerchantStatus.REJECTED
        entry = next(
            item for item in await journal(session) if item.merchant_id == merchant.id
        )
        assert "нарушение правил" in (entry.meta or {}).get("details", "")
        assert "не отправлено уведомление" in caplog.text
        # Сценарий закрыт и владелец вернулся в очередь, а не остался без экрана.
        assert state.state is None
        assert "отклонена" in message.last_sent.text


class TestButtonsHaveHandlers:
    """Кнопки очереди обязаны быть кому-то адресованы.

    Общий сторож (`tests/test_bot_texts.py`) проверяет это для всех клавиатур;
    здесь — точечно для новых, чтобы поломка была видна в своём файле. Кнопка
    без обработчика выглядит для владельца как «бот сломался»: индикатор
    крутится, и ничего не происходит.
    """

    async def test_every_moderation_button_is_handled(self) -> None:
        from tests.test_bot_texts import _callbacks_without_handler

        row = service.PendingRow(
            id=1, telegram_id=2, title=TITLE, created_at=utcnow()
        )
        produced = (
            callback_data_of(admin_keyboards.admin_menu(pending_total=1))
            | callback_data_of(
                admin_keyboards.pending_list([row], page=0, pages=2)
            )
            | callback_data_of(admin_keyboards.reject_prompt())
        )

        missing = await _callbacks_without_handler(produced)

        assert missing == set(), f"кнопки без обработчика: {sorted(missing)}"

    def test_screen_texts_come_from_the_catalog(self) -> None:
        """Экран пустой очереди — из каталога, а не из кода обработчика."""
        from invora.i18n import language

        with language("en"):
            text = admin_texts.pending_text([], page=0, total=0, pages=1)
        assert "No requests" in text
