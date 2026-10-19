"""Заявка на проверку мерчанта: форма, отправка и показ владельцу.

Проверяется то, ошибка в чём дороже всего:

  * **модерация возможна.** Без заявки владелец одобряет по названию бота,
    то есть наугад, — и модерация превращается в формальность;
  * **человек без доступа не заперт.** Он должен попасть в форму, а не в
    меню, которого у него нет, и не в глухой отказ;
  * **спама нет.** Уведомление уходит только при изменении содержимого,
    и не чаще раза в сутки (правила владельца);
  * **отказ не отнимает надежду.** Отклонённый может исправить заявку
    и отправить её заново — это обещано в руководстве и на витрине.

Заглушки Telegram — из `tests/bot_fakes.py`, база — фикстура `session`.
"""

from __future__ import annotations

from datetime import timedelta
from types import SimpleNamespace

import pytest

from invora.bot import admin_keyboards, admin_texts, keyboards, texts
from invora.bot.handlers import application
from invora.bot.middlewares import MerchantMiddleware
from invora.bot.states import ApplicationForm
from invora.core.config import Settings
from invora.db.models import AuditLog, Merchant, MerchantStatus, utcnow
from invora.services import admin as service
from invora.services import merchants as merchant_service
from invora.services.merchants import Application, MerchantError
from tests.bot_fakes import (
    FakeCallbackQuery,
    FakeMessage,
    FakeState,
    callback_data_of,
)

ADMIN_ID = 777
MERCHANT_ID = 555

SETTINGS = Settings(secret_key="", admin_telegram_ids=[ADMIN_ID])

FILLED = Application(
    what="Доступ к закрытому каналу с сигналами",
    link="@signal_bot",
    flow="Покупатель платит 10 USDT, бот присылает ссылку на канал на месяц.",
)


async def seed(
    session,
    *,
    telegram_id: int = MERCHANT_ID,
    status: MerchantStatus = MerchantStatus.PENDING,
    **fields,
) -> Merchant:
    merchant = Merchant(telegram_id=telegram_id, title="Бот «Ромашка»", status=status)
    for name, value in fields.items():
        setattr(merchant, name, value)
    session.add(merchant)
    await session.flush()
    return merchant


async def journal(session) -> list[AuditLog]:
    from sqlalchemy import select

    return list((await session.execute(select(AuditLog))).scalars().all())


class TestFieldRules:
    """Что считается заявкой, а что — опечаткой."""

    @pytest.mark.parametrize(
        "raw,expected",
        [
            ("@my_bot", "@my_bot"),
            ("my_bot", "@my_bot"),
            ("t.me/my_bot", "@my_bot"),
            ("https://t.me/my_bot", "@my_bot"),
            ("https://example.com/pay", "https://example.com/pay"),
            # `http` приводится к `https`: отказ из-за буквы «s» был бы придиркой.
            ("http://example.com/pay", "https://example.com/pay"),
        ],
    )
    def test_link_forms_are_normalized(self, raw: str, expected: str) -> None:
        assert merchant_service.clean_link(raw) == expected

    @pytest.mark.parametrize(
        "raw", ["", "   ", "https://", "мой бот", "https://localhost", "a"]
    )
    def test_unusable_link_is_refused(self, raw: str) -> None:
        with pytest.raises(MerchantError):
            merchant_service.clean_link(raw)

    def test_empty_meaning_is_refused(self) -> None:
        with pytest.raises(MerchantError):
            merchant_service.clean_what("   ")
        with pytest.raises(MerchantError):
            merchant_service.clean_flow("\n\t ")

    def test_too_long_is_refused_with_the_limit(self) -> None:
        with pytest.raises(MerchantError) as error:
            merchant_service.clean_flow("я" * (merchant_service.APPLICATION_FLOW_LIMIT + 1))
        assert str(merchant_service.APPLICATION_FLOW_LIMIT) in str(error.value)

    def test_complete_requires_all_three(self) -> None:
        assert FILLED.complete
        assert not Application(what="есть", link="@bot").complete


class TestSaving:
    """Запись заявки: первая отправка, повторная и правило «раз в сутки»."""

    async def test_first_submission_is_written_and_journaled(self, session) -> None:
        merchant = await seed(session)

        saved = await merchant_service.save_application(session, merchant, FILLED)

        assert saved.changed and saved.first
        assert merchant.application_what == FILLED.what
        assert merchant.application_link == FILLED.link
        assert merchant.application_flow == FILLED.flow
        assert merchant.application_at is not None
        entries = [item for item in await journal(session) if item.merchant_id == merchant.id]
        assert any(item.action == "application.submitted" for item in entries)

    async def test_identical_resubmission_is_not_a_change(self, session) -> None:
        """Тот же текст — не событие: ни записи, ни уведомления владельцу."""
        merchant = await seed(
            session,
            application_what=FILLED.what,
            application_link=FILLED.link,
            application_flow=FILLED.flow,
            application_at=utcnow(),
        )

        saved = await merchant_service.save_application(session, merchant, FILLED)

        assert not saved.changed
        assert not await journal(session), "неизменённая заявка попала в журнал"

    async def test_second_changed_submission_waits_a_day(self, session) -> None:
        """Правило против спама: не чаще одной отправки в сутки."""
        merchant = await seed(
            session,
            application_what=FILLED.what,
            application_link=FILLED.link,
            application_flow=FILLED.flow,
            application_at=utcnow() - timedelta(hours=2),
        )
        changed = Application(
            what=FILLED.what, link=FILLED.link, flow=FILLED.flow + " Уточнение."
        )

        with pytest.raises(MerchantError) as error:
            await merchant_service.save_application(session, merchant, changed)

        # В отказе есть КОГДА можно снова: иначе человек будет пробовать наугад.
        assert "UTC" in str(error.value)
        assert merchant.application_flow == FILLED.flow, "заявка записалась вопреки правилу"

    async def test_rejected_merchant_may_fix_it_immediately(self, session) -> None:
        """Отказ — это решение, а не наказание: ждать сутки после него нельзя."""
        merchant = await seed(
            session,
            status=MerchantStatus.REJECTED,
            application_what=FILLED.what,
            application_link=FILLED.link,
            application_flow=FILLED.flow,
            application_at=utcnow() - timedelta(minutes=10),
            application_reject_reason="не указан поток",
        )
        fixed = Application(what=FILLED.what, link=FILLED.link, flow="Подробный поток.")

        saved = await merchant_service.save_application(session, merchant, fixed)

        assert saved.changed
        assert merchant.status is MerchantStatus.PENDING, "заявка снова не ждёт решения"
        assert merchant.application_flow == "Подробный поток."

    async def test_day_old_submission_may_be_updated(self, session) -> None:
        merchant = await seed(
            session,
            application_what=FILLED.what,
            application_link=FILLED.link,
            application_flow=FILLED.flow,
            application_at=utcnow() - timedelta(days=2),
        )

        saved = await merchant_service.save_application(
            session, merchant, Application(what="Другое", link=FILLED.link, flow=FILLED.flow)
        )

        assert saved.changed and not saved.first


class TestDatesFromTheDatabase:
    """Дата заявки, прочитанная ИЗ БАЗЫ, обязана быть сравнимой.

    Живой риск, найденный при проверке утренней сводки: поле `application_at`
    одно время объявлялось без типа времени. SQLite не хранит зону, значение
    возвращалось без неё — и сравнение с «сейчас» падало TypeError. Снаружи это
    выглядело бы как «внутренняя ошибка» при повторной отправке заявки вместо
    честного «подождите сутки». Проверки ниже читают строку в НОВОЙ сессии:
    в той же сессии объект ещё держит значение с зоной, и ошибки не видно.
    """

    async def test_fresh_row_can_be_compared_and_refused(self, session_factory) -> None:
        async with session_factory() as session:
            merchant = Merchant(
                telegram_id=424_242,
                title="Бот «Ромашка»",
                status=MerchantStatus.PENDING,
                application_what=FILLED.what,
                application_link=FILLED.link,
                application_flow=FILLED.flow,
                application_at=utcnow() - timedelta(hours=2),
            )
            session.add(merchant)
            await session.commit()
            merchant_id = merchant.id

        async with session_factory() as session:
            loaded = await session.get(Merchant, merchant_id)
            changed = Application(
                what=loaded.application_what, link=loaded.application_link, flow="Другой"
            )
            with pytest.raises(MerchantError) as error:
                await merchant_service.save_application(session, loaded, changed)

        assert "сутки" in str(error.value), "вместо отказа вышла ошибка сравнения дат"

    async def test_fresh_day_old_row_is_updated(self, session_factory) -> None:
        async with session_factory() as session:
            merchant = Merchant(
                telegram_id=424_243,
                title="Бот «Ромашка»",
                status=MerchantStatus.PENDING,
                application_what=FILLED.what,
                application_link=FILLED.link,
                application_flow=FILLED.flow,
                application_at=utcnow() - timedelta(days=2),
            )
            session.add(merchant)
            await session.commit()
            merchant_id = merchant.id

        async with session_factory() as session:
            loaded = await session.get(Merchant, merchant_id)
            saved = await merchant_service.save_application(
                session,
                loaded,
                Application(what="Другое", link=FILLED.link, flow=FILLED.flow),
            )

        assert saved.changed, "заявка старше суток не обновилась"


class TestApproval:
    """Одобрение стирает причину отказа: она относилась к старому решению."""

    async def test_approval_clears_the_reason(self, session) -> None:
        merchant = await seed(
            session, status=MerchantStatus.REJECTED, application_reject_reason="спам"
        )

        await service.set_merchant_status(
            session, merchant, MerchantStatus.ACTIVE, admin_id=ADMIN_ID
        )

        assert merchant.status is MerchantStatus.ACTIVE
        assert merchant.application_reject_reason is None


class TestFormFlow:
    """Сценарий формы: заполнение с нуля, правка одного поля, отправка."""

    async def test_start_asks_the_first_question(self, session) -> None:
        merchant = await seed(session)
        state = FakeState()
        callback = FakeCallbackQuery(data="app:start", message=FakeMessage())

        await application.start(callback, merchant, state)

        assert state.state == ApplicationForm.what
        assert "Что вы продаёте" in callback.message.last_edit.text
        # Кнопка возврата ведёт к заявке, а не в меню: меню у него нет.
        assert "app:show" in callback_data_of(callback.message.last_edit.markup)

    async def test_filling_chain_ends_with_the_whole_application(self, session) -> None:
        merchant = await seed(session)
        state = FakeState()
        callback = FakeCallbackQuery(data="app:start", message=FakeMessage())
        await application.start(callback, merchant, state)

        first = FakeMessage(text=FILLED.what)
        await application.receive_field(first, state, session, merchant)
        assert state.state == ApplicationForm.link, "не спросили ссылку"

        second = FakeMessage(text="@signal_bot")
        await application.receive_field(second, state, session, merchant)
        assert state.state == ApplicationForm.flow, "не спросили поток"

        third = FakeMessage(text=FILLED.flow)
        await application.receive_field(third, state, session, merchant)

        assert state.state is None, "форма не закрылась"
        shown = third.bot.edited[-1][2]
        assert FILLED.what in shown and "@signal_bot" in shown
        assert "app:submit" in callback_data_of(keyboards.application_menu(submitted=False))

    async def test_one_field_edit_asks_only_that_field(self, session) -> None:
        """Правило владельца: правка строки не требует трёх ответов."""
        merchant = await seed(
            session,
            application_what=FILLED.what,
            application_link=FILLED.link,
            application_flow=FILLED.flow,
        )
        state = FakeState()
        callback = FakeCallbackQuery(data="app:field:link", message=FakeMessage())

        await application.ask_field(callback, merchant, state)

        assert state.state == ApplicationForm.link
        assert "ссылку" in callback.message.last_edit.text

        message = FakeMessage(text="https://example.com/pay")
        await application.receive_field(message, state, session, merchant)

        assert state.state is None, "после правки одного поля снова спрашивают остальные"

    async def test_bad_value_keeps_the_question(self, session) -> None:
        merchant = await seed(session)
        state = FakeState()
        state.state = ApplicationForm.link
        state.data["app_what"] = FILLED.what

        message = FakeMessage(text="это не ссылка")
        await application.receive_field(message, state, session, merchant)

        assert state.state == ApplicationForm.link, "состояние сброшено"
        assert "не распознана" in message.last_sent.text

    async def test_approval_mid_form_stops_the_input(self, session) -> None:
        """Одобрили, пока человек заполнял: ответ не должен уйти в никуда."""
        merchant = await seed(session, status=MerchantStatus.ACTIVE)
        state = FakeState()
        state.state = ApplicationForm.what

        message = FakeMessage(text="доступ к каналу")
        await application.receive_field(message, state, session, merchant)

        assert state.state is None, "форма осталась открытой"
        assert merchant.application_what is None, "ответ записался после одобрения"
        assert "больше не заполняется" in message.last_sent.text


class TestSubmission:
    """Отправка: уведомление владельцу, отсутствие спама, отказ после одобрения."""

    async def test_submission_notifies_the_owner_with_the_whole_request(
        self, session
    ) -> None:
        merchant = await seed(session, status=MerchantStatus.REJECTED)
        state = FakeState()
        state.data.update(
            app_what=FILLED.what, app_link=FILLED.link, app_flow=FILLED.flow
        )
        callback = FakeCallbackQuery(data="app:submit", message=FakeMessage())

        await application.submit(callback, merchant, state, session, SETTINGS)

        from invora.bot import rich

        sent = [item for item in callback.bot.rich if item[0] == ADMIN_ID]
        assert sent, "владелец не узнал о заявке"
        text = rich.plain_text(sent[-1][1])
        assert FILLED.what in text and "@signal_bot" in text and FILLED.flow in text
        assert "admin:pending:0" in callback_data_of(sent[-1][2])
        assert merchant.status is MerchantStatus.PENDING
        assert state.state is None

    async def test_unchanged_submission_says_so_and_is_silent(self, session) -> None:
        merchant = await seed(
            session,
            application_what=FILLED.what,
            application_link=FILLED.link,
            application_flow=FILLED.flow,
            application_at=utcnow() - timedelta(hours=1),
        )
        state = FakeState()
        callback = FakeCallbackQuery(data="app:submit", message=FakeMessage())

        await application.submit(callback, merchant, state, session, SETTINGS)

        assert callback.last_answer[1] is True, "не сказали, что менять нечего"
        assert callback.bot.rich == [] and callback.bot.sent == [], (
            "владельцу ушло уведомление без изменений"
        )

    async def test_too_soon_is_refused_with_the_time(self, session) -> None:
        merchant = await seed(
            session,
            application_what=FILLED.what,
            application_link=FILLED.link,
            application_flow=FILLED.flow,
            application_at=utcnow() - timedelta(hours=1),
        )
        state = FakeState()
        state.data.update(app_flow="Другой поток")
        callback = FakeCallbackQuery(data="app:submit", message=FakeMessage())

        await application.submit(callback, merchant, state, session, SETTINGS)

        assert callback.last_answer[1] is True
        assert "сутки" in (callback.last_answer[0] or "")
        assert merchant.application_flow == FILLED.flow

    async def test_approved_merchant_cannot_open_the_form(self, session) -> None:
        """Одобренному форма не нужна — и это не только отсутствие кнопки."""
        merchant = await seed(session, status=MerchantStatus.ACTIVE)
        state = FakeState()
        callback = FakeCallbackQuery(data="app:start", message=FakeMessage())

        await application.start(callback, merchant, state)

        assert state.state is None
        assert callback.last_answer[1] is True
        assert "больше не заполняется" in (callback.last_answer[0] or "")


class TestMiddlewareGate:
    """Кто и как проходит к форме, а кто получает один экран с одной кнопкой."""

    async def _run(self, session, event, *, state=None, user_id=MERCHANT_ID):
        called: dict = {}

        async def handler(event, data):  # noqa: ANN001, ANN202, ARG001
            called["ran"] = True
            return "ok"

        data = {
            "session": session,
            "settings": SETTINGS,
            "event_from_user": SimpleNamespace(id=user_id, full_name="Клиент"),
        }
        if state is not None:
            data["state"] = state
        await MerchantMiddleware()(handler, event, data)
        return called

    async def test_pending_gets_the_gate_instead_of_the_menu(self, session) -> None:
        await seed(session)
        message = FakeMessage(text="/start")

        called = await self._run(session, message)

        assert "ran" not in called, "мерчанта без доступа пустили в меню"
        assert "Заявка на проверке" in message.last_sent.text
        assert "app:start" in callback_data_of(message.last_sent.markup)

    async def test_rejected_sees_the_reason_and_the_way_back(self, session) -> None:
        await seed(
            session,
            status=MerchantStatus.REJECTED,
            application_what=FILLED.what,
            application_link=FILLED.link,
            application_flow=FILLED.flow,
            application_reject_reason="не указан поток",
        )
        message = FakeMessage(text="/start")

        await self._run(session, message)

        assert "не указан поток" in message.last_sent.text
        assert "Исправить" in str(message.last_sent.markup)
        assert "app:show" in callback_data_of(message.last_sent.markup)

    async def test_form_button_passes_through(self, session) -> None:
        await seed(session)
        callback = FakeCallbackQuery(data="app:start", message=FakeMessage())

        called = await self._run(session, callback)

        assert "ran" in called, "кнопку формы заблокировали"

    async def test_answer_to_a_question_passes_through(self, session) -> None:
        await seed(session)
        state = FakeState()
        state.state = ApplicationForm.link
        message = FakeMessage(text="https://example.com/pay")

        called = await self._run(session, message, state=state)

        assert "ran" in called, "ответ на вопрос формы не дошёл до обработчика"

    async def test_command_mid_form_resets_it(self, session) -> None:
        """`/start` посреди заполнения не должен уводить в меню, которого нет."""
        await seed(session)
        state = FakeState()
        state.state = ApplicationForm.link
        message = FakeMessage(text="/start")

        called = await self._run(session, message, state=state)

        assert "ran" not in called
        assert state.state is None, "форма осталась открытой"
        assert "Заявка на проверке" in message.last_sent.text

    async def test_active_merchant_is_not_gated(self, session) -> None:
        await seed(session, status=MerchantStatus.ACTIVE)
        message = FakeMessage(text="/start")

        called = await self._run(session, message)

        assert "ran" in called


class TestOwnerScreens:
    """Что владелец видит в очереди и в карточке — и что экран не ломается."""

    def test_queue_shows_what_the_merchant_sells(self) -> None:
        row = service.PendingRow(
            id=1,
            telegram_id=MERCHANT_ID,
            title="Ромашка",
            created_at=utcnow(),
            what=FILLED.what,
            link=FILLED.link,
            flow=FILLED.flow,
            submitted_at=utcnow(),
        )

        text = admin_texts.pending_text([row], page=0, total=1, pages=1)

        assert FILLED.what in text
        assert "@signal_bot" in text
        assert "🧵" in text

    def test_queue_says_when_there_is_no_request(self) -> None:
        row = service.PendingRow(
            id=1, telegram_id=MERCHANT_ID, title="Ромашка", created_at=utcnow()
        )

        text = admin_texts.pending_text([row], page=0, total=1, pages=1)

        assert "заявка не заполнена" in text

    def test_queue_of_worst_case_requests_fits_one_message(self) -> None:
        """Пять заявок предельной длины обязаны уложиться в одно сообщение.

        Telegram не принимает текст длиннее 4096 знаков, и отказ пришёл бы
        ровно тогда, когда заявок много, — то есть когда экран нужнее всего.
        Поэтому поля обрезаются в очереди (полный текст уходит уведомлением),
        и это проверяется числом, а не на глаз.
        """
        rows = [
            service.PendingRow(
                id=index,
                telegram_id=MERCHANT_ID + index,
                title="Очень длинное название бота " * 8,
                created_at=utcnow(),
                what="я" * 500,
                link="https://example.com/" + "x" * 280,
                flow="я" * 2000,
                submitted_at=utcnow(),
            )
            for index in range(5)
        ]

        text = admin_texts.pending_text(rows, page=0, total=5, pages=1)

        assert len(text) <= 4096, f"очередь не влезет в сообщение: {len(text)} знаков"

    def test_merchant_card_shows_the_request_and_the_reason(self) -> None:
        merchant = Merchant(
            telegram_id=MERCHANT_ID,
            title="Ромашка",
            status=MerchantStatus.REJECTED,
            application_what=FILLED.what,
            application_link=FILLED.link,
            application_flow=FILLED.flow,
            application_at=utcnow(),
            application_reject_reason="не указан поток",
        )
        card = service.MerchantCard(
            merchant=merchant,
            wallets=[],
            invoices_total=0,
            invoices_paid=0,
            unmatched_open=0,
            balance_minor=0,
            ledger=[],
            last_actions=[],
        )

        text = admin_texts.merchant_card_text(card)

        assert FILLED.what in text
        assert FILLED.flow in text
        assert "не указан поток" in text

    def test_card_of_a_merchant_without_a_request_says_so(self) -> None:
        merchant = Merchant(
            telegram_id=MERCHANT_ID, title="Ромашка", status=MerchantStatus.ACTIVE
        )
        card = service.MerchantCard(
            merchant=merchant,
            wallets=[],
            invoices_total=0,
            invoices_paid=0,
            unmatched_open=0,
            balance_minor=0,
            ledger=[],
            last_actions=[],
        )

        assert "Заявка не заполнена" in admin_texts.merchant_card_text(card)

    def test_notification_names_the_service_and_links_to_the_queue(self) -> None:
        merchant = Merchant(
            telegram_id=MERCHANT_ID,
            title="Ромашка",
            application_what=FILLED.what,
            application_link=FILLED.link,
            application_flow=FILLED.flow,
        )

        from invora.bot import rich

        text = rich.plain_text(admin_texts.application_notice(merchant, updated=False))

        assert "Новая заявка" in text
        assert FILLED.what in text and FILLED.link in text and FILLED.flow in text
        assert "admin:pending:0" in callback_data_of(admin_keyboards.pending_jump())


class TestScreenTexts:
    """Экран заявки собирается из каталога и не теряет пустые поля."""

    def test_empty_fields_are_named(self) -> None:
        text = texts.application_text(Application(what="Доступ"))

        assert "Доступ" in text
        assert "не заполнено" in text

    def test_rejected_screen_shows_the_reason(self) -> None:
        text = texts.application_text(FILLED, rejected_reason="не указан поток")

        assert "отклонена" in text.lower()
        assert "не указан поток" in text

    def test_rejection_without_a_reason_says_so(self) -> None:
        text = texts.application_text(FILLED, rejected_reason="")

        assert "Причина не указана" in text
