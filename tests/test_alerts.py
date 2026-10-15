"""Тревоги владельцу: попадают в очередь уведомлений и не повторяются.

Проверяется то, из-за чего механизм тревог обычно и перестаёт работать:
тревога, приходящая каждый проход цикла, перестаёт читаться, а тревога,
не попадающая в очередь, не приходит вовсе.
"""

from __future__ import annotations

from sqlalchemy import select

from invora.core.config import Settings
from invora.db.models import Merchant, MerchantNotification, Plan
from invora.services.alerts import alert_owners


def settings_with(*ids: int) -> Settings:
    return Settings(secret_key="", admin_telegram_ids=list(ids))


class TestAlertOwners:
    async def test_alert_reaches_the_owner(self, session) -> None:
        session.add(Merchant(telegram_id=900_001, title="Владелец", plan=Plan.FREE))
        await session.flush()

        placed = await alert_owners(
            session,
            settings=settings_with(900_001),
            text="отставание чтения цепи",
            dedup_key="lag:tron:12345",
        )

        assert placed == 1
        stored = (
            await session.execute(select(MerchantNotification))
        ).scalars().all()
        assert len(stored) == 1
        assert "отставание" in stored[0].text

    async def test_same_event_is_not_repeated(self, session) -> None:
        """Ключ описывает событие, поэтому повтор прохода не дублирует тревогу.

        Это главное свойство: цикл проходит каждые 15 секунд, и без него
        владелец получал бы одну и ту же тревогу десятки раз в час.
        """
        session.add(Merchant(telegram_id=900_002, title="Владелец", plan=Plan.FREE))
        await session.flush()

        first = await alert_owners(
            session, settings=settings_with(900_002), text="тревога", dedup_key="same"
        )
        second = await alert_owners(
            session, settings=settings_with(900_002), text="тревога", dedup_key="same"
        )

        assert (first, second) == (1, 0)
        stored = (await session.execute(select(MerchantNotification))).scalars().all()
        assert len(stored) == 1

    async def test_different_events_are_separate(self, session) -> None:
        """Разные события — разные тревоги, даже если текст совпал."""
        session.add(Merchant(telegram_id=900_003, title="Владелец", plan=Plan.FREE))
        await session.flush()

        await alert_owners(
            session, settings=settings_with(900_003), text="тревога", dedup_key="a"
        )
        await alert_owners(
            session, settings=settings_with(900_003), text="тревога", dedup_key="b"
        )

        stored = (await session.execute(select(MerchantNotification))).scalars().all()
        assert len(stored) == 2

    async def test_without_owners_nothing_happens(self, session) -> None:
        """Пустой список владельцев — не ошибка, а безопасное состояние."""
        assert (
            await alert_owners(
                session, settings=settings_with(), text="тревога", dedup_key="x"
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
            text="тревога",
            dedup_key="y",
        )

        assert placed == 0
        merchants = (await session.execute(select(Merchant))).scalars().all()
        assert merchants == []
