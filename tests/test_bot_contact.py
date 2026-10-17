"""Связь с мерчантом: владелец пишет первым, приостановленный пишет в поддержку.

Проверяется то, из-за чего это появилось: при выборочной проверке одобренных
мерчантов владельцу надо задать вопрос, а человеку на паузе — объясниться.
До этой правки разговор был невозможен с обеих сторон: написать первым было
нечем, а приостановленному middleware отвечал «доступ приостановлен» на любой
апдейт, включая кнопку поддержки.

Заглушки Telegram — из `tests/bot_fakes.py`, база — фикстура `session`.
"""

from __future__ import annotations

from types import SimpleNamespace

from sqlalchemy import select

from invora.bot import admin_keyboards, keyboards, texts
from invora.bot.handlers import admin, menu, support
from invora.bot.middlewares import MerchantMiddleware
from invora.bot.states import AdminForm, SupportForm
from invora.core.config import Settings
from invora.db.models import AuditLog, Merchant, MerchantStatus
from tests.bot_fakes import FakeCallbackQuery, FakeMessage, FakeState, callback_data_of

ADMIN_ID = 777
MERCHANT_ID = 555

SETTINGS = Settings(secret_key="", admin_telegram_ids=[ADMIN_ID])


async def seed(
    session,
    *,
    telegram_id: int = MERCHANT_ID,
    status: MerchantStatus = MerchantStatus.ACTIVE,
    language: str | None = "ru",
) -> Merchant:
    merchant = Merchant(
        telegram_id=telegram_id,
        title="Бот «Ромашка»",
        status=status,
        language=language,
    )
    session.add(merchant)
    await session.flush()
    return merchant


def unreachable(bot) -> None:  # noqa: ANN001 — заглушка бота
    """Сделать чат мерчанта недоступным: он заблокировал бота."""

    async def refuse(chat_id, text, **kwargs):  # noqa: ANN001, ANN202, ARG001
        raise RuntimeError("Forbidden: bot was blocked by the user")

    bot.send_message = refuse


class TestSuspendedGate:
    """Что видит мерчант на паузе и куда он может попасть."""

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

    async def test_pause_screen_offers_a_way_to_ask(self, session) -> None:
        """«Доступ приостановлен» без пути к человеку — это тупик."""
        await seed(session, status=MerchantStatus.SUSPENDED)
        message = FakeMessage(text="/start")

        called = await self._run(session, message)

        assert "ran" not in called
        text = message.last_sent.text
        assert "приостановлен" in text
        assert "напишите" in text, "не сказано, что можно спросить"
        assert "menu:support" in callback_data_of(message.last_sent.markup)

    async def test_support_button_passes_through(self, session) -> None:
        await seed(session, status=MerchantStatus.SUSPENDED)
        callback = FakeCallbackQuery(
            data="menu:support", message=FakeMessage(), user_id=MERCHANT_ID
        )

        called = await self._run(session, callback)

        assert "ran" in called, "приостановленному закрыли поддержку"

    async def test_support_text_passes_through(self, session) -> None:
        await seed(session, status=MerchantStatus.SUSPENDED)
        state = FakeState()
        state.state = SupportForm.message
        message = FakeMessage(text="почему меня остановили?")

        called = await self._run(session, message, state=state)

        assert "ran" in called, "обращение приостановленного не дошло до бота"

    async def test_cancel_of_support_passes_through(self, session) -> None:
        await seed(session, status=MerchantStatus.SUSPENDED)
        state = FakeState()
        state.state = SupportForm.message
        callback = FakeCallbackQuery(
            data="nav:cancel", message=FakeMessage(), user_id=MERCHANT_ID
        )

        called = await self._run(session, callback)

        assert "ran" in called, "из поддержки некуда выйти"

    async def test_pending_merchant_still_cannot_reach_support(self, session) -> None:
        """Ждущий проверки пишет заявку, а не в поддержку: так решено."""
        await seed(session, status=MerchantStatus.PENDING)
        callback = FakeCallbackQuery(
            data="menu:support", message=FakeMessage(), user_id=MERCHANT_ID
        )

        called = await self._run(session, callback)

        assert "ran" not in called
        assert "Заявка на проверке" in callback.message.last_edit.text

    async def test_cancel_for_suspended_shows_the_gate_not_the_menu(self, session) -> None:
        """«Отмена» не должна возвращать меню, которого у человека нет."""
        merchant = await seed(session, status=MerchantStatus.SUSPENDED)
        state = FakeState()
        state.state = SupportForm.message
        callback = FakeCallbackQuery(
            data="nav:cancel", message=FakeMessage(), user_id=MERCHANT_ID
        )

        await menu.cancel(callback, session, merchant, state, False)

        assert state.state is None
        assert "приостановлен" in callback.message.last_edit.text
        assert "menu:support" in callback_data_of(callback.message.last_edit.markup)


class TestSupportFromPause:
    """Обращение с паузы: доходит до владельца, ответ приходит в тот же чат."""

    async def test_message_reaches_the_owner_without_a_dead_button(self, session) -> None:
        merchant = await seed(session, status=MerchantStatus.SUSPENDED)
        state = FakeState()
        state.state = SupportForm.message
        message = FakeMessage(text="прошу объяснить причину паузы")

        await support.receive_support(message, merchant, state, SETTINGS)

        assert state.state is None
        to_owner = [item for item in message.bot.sent if item.chat.id == ADMIN_ID]
        assert to_owner, "обращение не дошло до владельца"
        assert "прошу объяснить причину паузы" in to_owner[-1].text
        # Подтверждение мерчанту — без «В меню»: этого экрана у него нет.
        answer = message.last_sent
        assert answer.markup is None, "приостановленному показали кнопку «В меню»"

    async def test_active_merchant_still_gets_the_menu_button(self, session) -> None:
        merchant = await seed(session, status=MerchantStatus.ACTIVE)
        state = FakeState()
        state.state = SupportForm.message
        message = FakeMessage(text="вопрос про вебхук")

        await support.receive_support(message, merchant, state, SETTINGS)

        assert "menu:main" in callback_data_of(message.last_sent.markup)


class TestOwnerWrites:
    """Владелец пишет первым: карточка, приглашение, доставка и отказ."""

    def test_card_offers_to_write(self) -> None:
        markup = admin_keyboards.merchant_card(merchant_id=1, is_active=True, page=0)
        assert "admin:write:1" in callback_data_of(markup)
        assert "Написать" in str(markup)

    def test_card_offers_to_write_even_when_suspended(self) -> None:
        """Вопрос задают и тому, кого только что остановили, — это и есть выяснение."""
        markup = admin_keyboards.merchant_card(merchant_id=1, is_active=False, page=0)
        assert "admin:write:1" in callback_data_of(markup)

    async def test_ask_sets_the_state_and_names_the_merchant(self, session) -> None:
        merchant = await seed(session)
        state = FakeState()
        callback = FakeCallbackQuery(
            data=f"admin:write:{merchant.id}", message=FakeMessage(), user_id=ADMIN_ID
        )

        await admin.ask_write(callback, session, state, True)

        assert state.state == AdminForm.write_merchant
        assert state.data["write_merchant_id"] == merchant.id
        assert str(merchant.telegram_id) in callback.message.last_edit.text
        assert f"admin:merchant:{merchant.id}" in callback_data_of(
            callback.message.last_edit.markup
        )

    async def test_text_is_delivered_with_the_frame_in_merchant_language(
        self, session
    ) -> None:
        merchant = await seed(session, language="en")
        state = FakeState()
        state.state = AdminForm.write_merchant
        state.data["write_merchant_id"] = merchant.id
        message = FakeMessage(text="What exactly do you sell?", user_id=ADMIN_ID)

        await admin.send_write(message, state, session, True)

        assert state.state is None
        assert message.deleted == 1, "набранный текст остался в переписке после отправки"
        sent = [item for item in message.bot.sent if item.chat.id == merchant.telegram_id]
        assert sent, "мерчант не получил сообщение"
        assert "Message from the service owner" in sent[-1].text
        assert "What exactly do you sell?" in sent[-1].text
        # Кнопка «Поддержка» есть у активного: ответить можно одним нажатием.
        assert "menu:support" in callback_data_of(sent[-1].reply_markup)

    async def test_markup_in_the_owner_text_does_not_break_the_message(
        self, session
    ) -> None:
        merchant = await seed(session)
        state = FakeState()
        state.state = AdminForm.write_merchant
        state.data["write_merchant_id"] = merchant.id
        message = FakeMessage(text="<b>важно</b> & <script>", user_id=ADMIN_ID)

        await admin.send_write(message, state, session, True)

        body = message.bot.sent[-1].text
        assert "<b>важно</b>" not in body
        assert "&lt;b&gt;важно&lt;/b&gt;" in body

    async def test_write_is_written_to_the_journal(self, session) -> None:
        merchant = await seed(session)
        state = FakeState()
        state.state = AdminForm.write_merchant
        state.data["write_merchant_id"] = merchant.id
        message = FakeMessage(text="уточните поток", user_id=ADMIN_ID)

        await admin.send_write(message, state, session, True)

        entries = list((await session.execute(select(AuditLog))).scalars())
        entry = next(item for item in entries if item.merchant_id == merchant.id)
        assert entry.action == "merchant.messaged"
        assert entry.actor == f"admin:{ADMIN_ID}"

    async def test_undelivered_message_is_reported_and_not_lost(
        self, session
    ) -> None:
        """Не доставлено — так и сказано, текст остаётся у владельца."""
        merchant = await seed(session)
        state = FakeState()
        state.state = AdminForm.write_merchant
        state.data["write_merchant_id"] = merchant.id
        message = FakeMessage(text="проверяем поток", user_id=ADMIN_ID)
        unreachable(message.bot)

        await admin.send_write(message, state, session, True)

        assert message.deleted == 0, "текст удалён, хотя не дошёл"
        assert state.state == AdminForm.write_merchant, "сценарий закрыт без доставки"
        assert "Не доставлено" in message.last_sent.text
        assert "заблокировать" in message.last_sent.text

    async def test_too_long_text_is_refused_before_sending(self, session) -> None:
        merchant = await seed(session)
        state = FakeState()
        state.state = AdminForm.write_merchant
        state.data["write_merchant_id"] = merchant.id
        message = FakeMessage(text="я" * (admin.MERCHANT_MESSAGE_LIMIT + 1), user_id=ADMIN_ID)

        await admin.send_write(message, state, session, True)

        assert message.bot.sent == [], "слишком длинный текст всё-таки отправлен"
        assert "Слишком длинно" in message.last_sent.text
        assert state.state == AdminForm.write_merchant

    async def test_pending_merchant_gets_no_reply_promise(self, session) -> None:
        """У ждущего проверки двери в поддержку нет — не обещаем её."""
        merchant = await seed(session, status=MerchantStatus.PENDING)
        state = FakeState()
        state.state = AdminForm.write_merchant
        state.data["write_merchant_id"] = merchant.id
        message = FakeMessage(text="заполните, пожалуйста, поток", user_id=ADMIN_ID)

        await admin.send_write(message, state, session, True)

        body = message.bot.sent[-1].text
        assert "Поддержку" not in body
        assert message.bot.sent[-1].reply_markup is None

    async def test_empty_text_is_refused(self, session) -> None:
        merchant = await seed(session)
        state = FakeState()
        state.state = AdminForm.write_merchant
        state.data["write_merchant_id"] = merchant.id
        message = FakeMessage(text="   ", user_id=ADMIN_ID)

        await admin.send_write(message, state, session, True)

        assert message.bot.sent == []
        assert state.state == AdminForm.write_merchant


class TestOwnerMessageText:
    """Рамка сообщения: язык мерчанта, экранирование и честное обещание ответа."""

    def test_reply_hint_appears_only_when_the_door_is_open(self) -> None:
        with_hint = texts.owner_message_text("текст", can_reply=True)
        without = texts.owner_message_text("текст", can_reply=False)

        assert "Поддержку" in with_hint
        assert "Поддержку" not in without

    def test_frame_is_translated_but_the_words_are_not(self) -> None:
        from invora.i18n import language

        with language("en"):
            body = texts.owner_message_text("привет", can_reply=False)

        assert "Message from the service owner" in body
        assert "привет" in body, "чужие слова переводить нельзя"

    def test_gate_screen_names_the_action(self) -> None:
        assert "напишите" in texts.access_gate_text()
        assert "menu:support" in callback_data_of(keyboards.support_button())
