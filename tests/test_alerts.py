"""Тревоги владельцу: попадают в очередь уведомлений и не повторяются.

Проверяется то, из-за чего механизм тревог обычно и перестаёт работать:
тревога, приходящая каждый проход цикла, перестаёт читаться, а тревога,
не попавшая в очередь, не приходит вовсе.

Отдельно проверяется язык: текст собирается НА КАЖДОГО получателя, поэтому
у двух владельцев с разными языками тревоги обязаны быть на разных языках.
Собери мы строку один раз — второй получил бы язык первого, и заметить это
можно было бы только в живом чате.
"""

from __future__ import annotations

from sqlalchemy import select

from invora.core.config import Settings
from invora.db.models import Merchant, MerchantNotification, Plan
from invora.services.alerts import alert_owners

#: Ключ каталога, у которого фиксирован набор подстановок. Назван не «KEY»
#: намеренно: статический сканер Amvera принял `KEY = "alert.owner.lag"`
#: за сохранённый секрет и попросил убрать его в «Секреты». Имя переменной
#: ничего не стоит, а ложное предупреждение при каждой сборке — стоит.
MESSAGE_ID = "alert.owner.lag"
VALUES = {"network": "tron", "lag": 500, "cursor": 1000, "head": 1500}


def settings_with(*ids: int) -> Settings:
    return Settings(secret_key="", admin_telegram_ids=list(ids))


class TestAlertOwners:
    async def test_alert_reaches_the_owner(self, session) -> None:
        session.add(Merchant(telegram_id=900_001, title="Владелец", plan=Plan.FREE))
        await session.flush()

        placed = await alert_owners(
            session,
            settings=settings_with(900_001),
            key=MESSAGE_ID,
            values=VALUES,
            dedup_key="lag:tron:12345",
        )

        assert placed == 1
        stored = (await session.execute(select(MerchantNotification))).scalars().all()
        assert len(stored) == 1
        assert "Отставание" in stored[0].text
        assert "500" in stored[0].text and "tron" in stored[0].text

    async def test_same_event_is_not_repeated(self, session) -> None:
        """Ключ описывает событие, поэтому повтор прохода не дублирует тревогу.

        Это главное свойство: цикл проходит каждые 15 секунд, и без него
        владелец получал бы одну и ту же тревогу десятки раз в час.
        """
        session.add(Merchant(telegram_id=900_002, title="Владелец", plan=Plan.FREE))
        await session.flush()

        first = await alert_owners(
            session,
            settings=settings_with(900_002),
            key=MESSAGE_ID,
            values=VALUES,
            dedup_key="same",
        )
        second = await alert_owners(
            session,
            settings=settings_with(900_002),
            key=MESSAGE_ID,
            values=VALUES,
            dedup_key="same",
        )

        assert (first, second) == (1, 0)
        stored = (await session.execute(select(MerchantNotification))).scalars().all()
        assert len(stored) == 1

    async def test_different_events_are_separate(self, session) -> None:
        """Разные события — разные тревоги, даже если текст совпал."""
        session.add(Merchant(telegram_id=900_003, title="Владелец", plan=Plan.FREE))
        await session.flush()

        await alert_owners(
            session,
            settings=settings_with(900_003),
            key=MESSAGE_ID,
            values=VALUES,
            dedup_key="a",
        )
        await alert_owners(
            session,
            settings=settings_with(900_003),
            key=MESSAGE_ID,
            values=VALUES,
            dedup_key="b",
        )

        stored = (await session.execute(select(MerchantNotification))).scalars().all()
        assert len(stored) == 2

    async def test_without_owners_nothing_happens(self, session) -> None:
        """Пустой список владельцев — не ошибка, а безопасное состояние."""
        assert (
            await alert_owners(
                session,
                settings=settings_with(),
                key=MESSAGE_ID,
                values=VALUES,
                dedup_key="x",
            )
            == 0
        )

    async def test_merchant_is_not_invented(self, session) -> None:
        """Заводить мерчанта тому, кто боту не писал, нельзя.

        Такому человеку некуда доставить: чата нет. Запись в базе создала бы
        видимость настроенной тревоги, которой на самом деле нет.
        """
        placed = await alert_owners(
            session,
            settings=settings_with(999_999),
            key=MESSAGE_ID,
            values=VALUES,
            dedup_key="y",
        )

        assert placed == 0
        merchants = (await session.execute(select(Merchant))).scalars().all()
        assert merchants == []

    async def test_each_owner_gets_his_own_language(self, session) -> None:
        """У двух владельцев с разными языками тревоги на разных языках."""
        session.add(
            Merchant(telegram_id=900_004, title="Владелец", plan=Plan.FREE, language="ru")
        )
        session.add(
            Merchant(telegram_id=900_005, title="Owner", plan=Plan.FREE, language="en")
        )
        await session.flush()

        placed = await alert_owners(
            session,
            settings=settings_with(900_004, 900_005),
            key=MESSAGE_ID,
            values=VALUES,
            dedup_key="two-owners",
        )

        assert placed == 2
        stored = (await session.execute(select(MerchantNotification))).scalars().all()
        texts = {row.merchant_id: row.text for row in stored}
        russian = texts[1]
        english = texts[2]
        assert "Отставание" in russian or "отставание" in russian
        assert "does not catch up" in english

    async def test_unknown_language_is_russian_for_the_operator(self, session) -> None:
        """Оператор сервиса — русскоязычный, и журналы сервиса по-русски.

        Поэтому неизвестный язык у тревоги даёт русский текст, а не английский:
        это сообщение адресовано тому, кто ведёт сервис, а не клиенту.
        """
        session.add(Merchant(telegram_id=900_006, title="Владелец", plan=Plan.FREE))
        await session.flush()

        await alert_owners(
            session,
            settings=settings_with(900_006),
            key=MESSAGE_ID,
            values=VALUES,
            dedup_key="unknown-language",
        )

        stored = (await session.execute(select(MerchantNotification))).scalars().all()
        assert "Отставание" in stored[0].text
