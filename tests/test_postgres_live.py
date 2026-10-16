"""Тесты против настоящего PostgreSQL. Включаются заданным DSN.

Все прочие тесты идут на SQLite, поэтому поведение, которое есть только
в PostgreSQL, иначе осталось бы непроверенным: `NUMERIC(38,0)` для больших
сумм, `SKIP LOCKED` в очереди и частичные уникальные индексы с настоящей
изоляцией транзакций.

Запуск:
    $env:INVORA_TEST_POSTGRES_URL="postgresql+asyncpg://user:pass@host:5432/db"
    pytest tests/test_postgres_live.py -q

ОНИ ПРОВЕРЯЮТСЯ НА ЖИВОЙ БАЗЕ AMVERA и уже один раз прошли против неё.
«Пропущено 19» в обычном прогоне означает не «базу не проверить», а «DSN
не подставлен». Поэтому в CI поднимается PostgreSQL, а прогон объявляется
обязательным (`INVORA_REQUIRE_POSTGRES=1`): при пустом DSN тесты не
пропускаются, а падают — набор, который пропускается всегда, ничего не
проверяет, и заметить это по зелёному логу невозможно.

БЕЗОПАСНОСТЬ: тесты работают в отдельной схеме `invora_test` и удаляют только
её. Схема `public` не трогается никогда, поэтому запускать их можно и против
рабочей базы. Всё равно указывайте отдельную базу, если есть выбор.
"""

from __future__ import annotations

import asyncio
import os
from contextlib import asynccontextmanager
from decimal import Decimal

import pytest
import pytest_asyncio
from sqlalchemy import func, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from invora.core.money import Asset, to_raw
from invora.core.security import SecretBox
from invora.db.models import (
    DeliveryStatus,
    Invoice,
    InvoiceStatus,
    LedgerEntry,
    LedgerKind,
    Merchant,
    Wallet,
    WalletMode,
    WebhookDelivery,
    utcnow,
)
from invora.db.session import init_models
from invora.services import billing
from invora.services.billing import BillingError
from invora.services.invoices import create_invoice
from invora.services.merchants import add_wallet, get_or_create_merchant
from invora.webhooks.dispatcher import WebhookDispatcher
from invora.workers.delivery import WebhookDeliveryWorker

URL_ENV = "INVORA_TEST_POSTGRES_URL"
#: Флаг «пропускать нельзя». Ставится там, где база заведомо есть (CI): тесты,
#: которые пропускаются всегда, ничего не проверяют, и «пропущено 19» в логе
#: выглядит как порядок. Здесь лучше громкая ошибка: она означает, что прогон
#: настроен неверно, а не что проверять нечего.
REQUIRE_ENV = "INVORA_REQUIRE_POSTGRES"
#: Отдельная схема: рабочая база не должна пострадать от прогона тестов.
SCHEMA = "invora_test"

USDT_CONTRACT = "TR7NHqjeKQxGTCi8q8ZY4pL8otSzgjLj6t"
EVM_WALLET = "0x" + "22" * 20
BSC_USDT = "0x55d398326f99059ff775485246999027b3197955"
BSC_ASSET = Asset(network="bsc", symbol="USDT", contract=BSC_USDT, decimals=18)
TEN_TOKENS = 10**19


async def _service_wallet(session, network: str = "tron"):  # noqa: ANN001, ANN202
    """Наш адрес приёма: в пульте он становится кошельком служебного мерчанта."""
    return await billing.ensure_service_wallet(
        session, network=network, address=USDT_CONTRACT
    )


def dsn() -> str | None:
    raw = os.environ.get(URL_ENV, "").strip()
    if not raw:
        return None
    if raw.startswith("postgresql://"):
        return raw.replace("postgresql://", "postgresql+asyncpg://", 1)
    return raw


def _required() -> bool:
    return os.environ.get(REQUIRE_ENV, "").strip().lower() in ("1", "true", "yes")


if dsn() is None and _required():
    # Падение на сборке, а не пропуск: если прогон объявлен обязательным,
    # отсутствие DSN — это ошибка настройки, и молчать о ней нельзя.
    raise RuntimeError(
        f"{REQUIRE_ENV} задан, но {URL_ENV} пуст: проверки PostgreSQL "
        "обязаны выполняться, а не пропускаться"
    )

pytestmark = pytest.mark.skipif(
    dsn() is None,
    reason=f"не задан {URL_ENV}: тесты PostgreSQL пропущены",
)


@asynccontextmanager
async def _schema_engine():
    url = dsn()
    assert url is not None
    admin = create_async_engine(url, isolation_level="AUTOCOMMIT")
    async with admin.connect() as connection:
        await connection.execute(text(f'DROP SCHEMA IF EXISTS "{SCHEMA}" CASCADE'))
        await connection.execute(text(f'CREATE SCHEMA "{SCHEMA}"'))

    engine = create_async_engine(
        url, connect_args={"server_settings": {"search_path": SCHEMA}}
    )
    await init_models(engine)
    try:
        yield engine
    finally:
        await engine.dispose()
        async with admin.connect() as connection:
            await connection.execute(text(f'DROP SCHEMA IF EXISTS "{SCHEMA}" CASCADE'))
        await admin.dispose()


@pytest_asyncio.fixture
async def pg_engine():
    async with _schema_engine() as engine:
        yield engine


@pytest_asyncio.fixture
async def pg_factory(pg_engine):
    return async_sessionmaker(pg_engine, expire_on_commit=False)


@pytest_asyncio.fixture
async def pg_session(pg_factory):
    async with pg_factory() as session:
        yield session


class TestDialect:
    async def test_really_postgresql(self, pg_session) -> None:
        version = await pg_session.scalar(text("SHOW server_version"))
        assert version

    async def test_money_column_type_is_numeric(self, pg_session) -> None:
        """Главная причина этих тестов: на SQLite тип другой."""
        rows = (
            await pg_session.execute(
                text(
                    "SELECT data_type, numeric_precision, numeric_scale "
                    "FROM information_schema.columns "
                    "WHERE table_schema = :schema AND table_name = 'invoices' "
                    "AND column_name = 'amount_raw'"
                ),
                {"schema": SCHEMA},
            )
        ).all()
        assert rows, "колонка amount_raw не найдена"
        data_type, precision, scale = rows[0]
        assert data_type == "numeric"
        assert (precision, scale) == (38, 0)


class TestLargeAmounts:
    async def test_amount_above_bigint_roundtrip(self, pg_session) -> None:
        merchant, _ = await get_or_create_merchant(pg_session, 900_001, title="PG")
        wallet = await add_wallet(
            pg_session,
            merchant,
            network="bsc",
            asset_symbol="USDT",
            address=EVM_WALLET,
        )
        invoice, _, _ = await create_invoice(
            pg_session,
            merchant=merchant,
            wallet=wallet,
            asset=BSC_ASSET,
            amount_base_raw=TEN_TOKENS,
            confirmations_required=15,
            ttl_seconds=1800,
            tolerance_bps=100,
        )
        await pg_session.commit()
        await pg_session.refresh(invoice)

        assert invoice.amount_base_raw == TEN_TOKENS
        assert invoice.amount_raw > TEN_TOKENS

    async def test_two_large_values_stay_distinct(self, pg_session) -> None:
        merchant, _ = await get_or_create_merchant(pg_session, 900_002, title="PG")
        wallet = await add_wallet(
            pg_session,
            merchant,
            network="bsc",
            asset_symbol="USDT",
            address=EVM_WALLET,
        )
        first, _, _ = await create_invoice(
            pg_session,
            merchant=merchant,
            wallet=wallet,
            asset=BSC_ASSET,
            amount_base_raw=TEN_TOKENS,
            confirmations_required=15,
            ttl_seconds=1800,
            tolerance_bps=100,
        )
        second, _, _ = await create_invoice(
            pg_session,
            merchant=merchant,
            wallet=wallet,
            asset=BSC_ASSET,
            amount_base_raw=TEN_TOKENS + 1,
            confirmations_required=15,
            ttl_seconds=1800,
            tolerance_bps=100,
        )
        await pg_session.commit()
        await pg_session.refresh(first)
        await pg_session.refresh(second)

        assert first.amount_base_raw == TEN_TOKENS
        assert second.amount_base_raw == TEN_TOKENS + 1

    async def test_exact_arithmetic_survives_readback(self, pg_session) -> None:
        merchant, _ = await get_or_create_merchant(pg_session, 900_003, title="PG")
        wallet = await add_wallet(
            pg_session,
            merchant,
            network="tron",
            asset_symbol="USDT",
            address=USDT_CONTRACT,
        )
        tron = Asset(network="tron", symbol="USDT", contract=USDT_CONTRACT, decimals=6)
        invoice, _, _ = await create_invoice(
            pg_session,
            merchant=merchant,
            wallet=wallet,
            asset=tron,
            amount_base_raw=to_raw(Decimal("10"), 6),
            confirmations_required=19,
            ttl_seconds=1800,
            tolerance_bps=100,
        )
        await pg_session.commit()
        await pg_session.refresh(invoice)

        assert invoice.amount_base_raw == 10_000_000
        assert invoice.amount_raw - invoice.amount_base_raw == invoice.tail


class TestPartialIndexes:
    async def _seed(self, session) -> tuple[Merchant, Wallet]:
        merchant, _ = await get_or_create_merchant(session, 900_010, title="PG")
        wallet = await add_wallet(
            session, merchant, network="tron", asset_symbol="USDT", address=USDT_CONTRACT
        )
        return merchant, wallet

    async def test_active_duplicate_is_blocked(self, pg_session) -> None:
        merchant, wallet = await self._seed(pg_session)
        first, _, _ = await create_invoice(
            pg_session,
            merchant=merchant,
            wallet=wallet,
            asset=Asset(network="tron", symbol="USDT", contract=USDT_CONTRACT, decimals=6),
            amount_base_raw=10_000_000,
            confirmations_required=19,
            ttl_seconds=1800,
            tolerance_bps=100,
        )
        await pg_session.commit()

        duplicate = Invoice(
            merchant_id=merchant.id,
            wallet_id=wallet.id,
            network="tron",
            asset="USDT",
            contract=USDT_CONTRACT,
            decimals=6,
            amount_raw=first.amount_raw,
            amount_base_raw=first.amount_base_raw,
            tail=first.tail,
            status=InvoiceStatus.PENDING,
            tolerance_bps=100,
            confirmations_required=19,
            expires_at=first.expires_at,
        )
        pg_session.add(duplicate)
        with pytest.raises(IntegrityError):
            await pg_session.flush()
        await pg_session.rollback()

    async def test_inactive_duplicate_is_allowed(self, pg_session) -> None:
        """Частичный индекс: занятой считается только активная сумма.

        Проверяется прямой вставкой той же суммы, а не вторым `create_invoice`:
        тот подобрал бы свободный хвост, и тест не проверил бы ничего.
        """
        merchant, wallet = await self._seed(pg_session)
        asset = Asset(network="tron", symbol="USDT", contract=USDT_CONTRACT, decimals=6)
        first, _, _ = await create_invoice(
            pg_session,
            merchant=merchant,
            wallet=wallet,
            asset=asset,
            amount_base_raw=10_000_000,
            confirmations_required=19,
            ttl_seconds=1800,
            tolerance_bps=100,
        )
        first.status = InvoiceStatus.EXPIRED
        await pg_session.flush()

        duplicate = Invoice(
            merchant_id=merchant.id,
            wallet_id=wallet.id,
            network="tron",
            asset="USDT",
            contract=USDT_CONTRACT,
            decimals=6,
            amount_raw=first.amount_raw,
            amount_base_raw=first.amount_base_raw,
            tail=first.tail,
            status=InvoiceStatus.PENDING,
            tolerance_bps=100,
            confirmations_required=19,
            expires_at=first.expires_at,
        )
        pg_session.add(duplicate)
        await pg_session.flush()  # именно здесь раньше падало бы
        await pg_session.commit()

        assert duplicate.id is not None
        assert duplicate.amount_raw == first.amount_raw


class TestSkipLocked:
    """`SKIP LOCKED` есть только в PostgreSQL — на SQLite этой ветки нет."""

    async def _seed_delivery(self, factory) -> None:
        async with factory() as session:
            merchant = Merchant(telegram_id=900_020, title="PG", webhook_url="https://x.test/h")
            session.add(merchant)
            await session.flush()
            session.add(
                WebhookDelivery(
                    merchant_id=merchant.id,
                    event_type="payment.confirmed",
                    url="https://x.test/h",
                    payload={"invoice_id": "x"},
                    status=DeliveryStatus.PENDING,
                    attempt=0,
                    next_attempt_at=utcnow(),
                )
            )
            await session.commit()

    def _worker(self, factory) -> WebhookDeliveryWorker:
        return WebhookDeliveryWorker(
            session_factory=factory,
            dispatcher=WebhookDispatcher(max_attempts=1),
            secret_box=SecretBox(SecretBox.generate_key()),
        )

    async def test_second_worker_does_not_block(self, pg_factory) -> None:
        """Занятая строка пропускается, а не ждёт освобождения.

        Без SKIP LOCKED второй воркер встал бы в ожидание блокировки, и очередь
        встала бы целиком при одном медленном получателе.
        """
        await self._seed_delivery(pg_factory)
        worker = self._worker(pg_factory)

        async with pg_factory() as holder:
            first = await worker.claim(holder, utcnow(), 10)
            assert len(first) == 1

            async with pg_factory() as other:
                second = await asyncio.wait_for(
                    worker.claim(other, utcnow(), 10), timeout=5
                )
                assert second == []
            await holder.commit()

    async def test_row_is_available_after_commit(self, pg_factory) -> None:
        await self._seed_delivery(pg_factory)
        worker = self._worker(pg_factory)

        async with pg_factory() as holder:
            first = await worker.claim(holder, utcnow(), 10)
            assert len(first) == 1
            await holder.rollback()  # аренда отменена

        async with pg_factory() as other:
            again = await worker.claim(other, utcnow(), 10)
            assert len(again) == 1
            await other.rollback()

    async def test_lease_prevents_double_claim_after_commit(self, pg_factory) -> None:
        await self._seed_delivery(pg_factory)
        worker = self._worker(pg_factory)

        async with pg_factory() as session:
            assert len(await worker.claim(session, utcnow(), 10)) == 1
            await session.commit()

        async with pg_factory() as session:
            # Аренда сдвинула срок вперёд, поэтому строка занята.
            assert await worker.claim(session, utcnow(), 10) == []

    async def test_dialect_branch_is_actually_used(self, pg_session) -> None:
        """Проверка, что ветка с SKIP LOCKED действительно выбрана."""
        from invora.workers.delivery import dialect_name

        assert dialect_name(pg_session) == "postgresql"


class TestConcurrencyOfMoney:
    """Свойства денег, которые в SQLite проверить нельзя.

    ЗАЧЕМ ОТДЕЛЬНЫЙ КЛАСС. Защита денег держится на блокировке строки
    (`SELECT ... FOR UPDATE`) и уникальных индексах. В SQLite `FOR UPDATE`
    не делает НИЧЕГО, а транзакции настолько последовательны, что гонку там
    не воспроизвести: тесты проходят при полностью снятой защите. Это и был
    непроверенный пробел — утверждение «блокировка спасает» жило
    в комментариях, но не в проверках.

    ЧЕСТНОЕ ПРЕДУПРЕЖДЕНИЕ О ТЕСТАХ «ДВЕ ОДНОВРЕМЕННЫЕ ПРОВЕРКИ». Опыт
    показал: такие тесты НЕ доказывают работу блокировки. При снятой
    блокировке они тоже проходят, если планировщик развёл транзакции
    по времени: вторая проверка успевает увидеть уже созданное движение
    и отказать по обычной проверке. Исход зависит от планировщика, а значит
    ничего не гарантирует.

    Поэтому механизмы проверяются отдельно и детерминированно: блокировка
    обязана ОСТАНОВИТЬ вторую транзакцию, а уникальный индекс — не пустить
    второй дубль. Плюс отдельный тест показывает, что без блокировки дубли
    действительно появляются: опасность не выдумана.
    """

    PACKAGE = None  # заполняется фикстурой ниже

    @pytest.fixture(autouse=True)
    def _package(self) -> None:
        from invora.core.tariffs import find_package

        self.__class__.PACKAGE = find_package("start")

    async def _merchant_id(self, factory, telegram_id: int) -> int:  # noqa: ANN001
        async with factory() as session:
            merchant, _ = await get_or_create_merchant(session, telegram_id)
            await session.commit()
            return merchant.id

    async def _run_both(self, factory, action) -> list[str]:  # noqa: ANN001
        """Запустить одно и то же действие в двух независимых соединениях.

        В отказе возвращается и текст причины: без него разбирать падение
        теста пришлось бы на ощупь.
        """

        async def attempt() -> str:
            async with factory() as session:
                try:
                    await action(session)
                    await session.commit()
                    return "сделано"
                except BillingError as exc:
                    await session.rollback()
                    return f"отказано: {exc}"

        return list(await asyncio.gather(attempt(), attempt()))

    async def _pay_for_package(self, factory, telegram_id: int):  # noqa: ANN001
        """Свежий покупатель с оплаченным счётом на пополнение."""
        merchant_id = await self._merchant_id(factory, telegram_id)
        async with factory() as session:
            merchant = await session.get(Merchant, merchant_id)
            # Наш адрес приёма — из пульта, то есть из базы: настройки в этом
            # больше не участвуют, и счёт за пакет выставляется на кошелёк
            # служебного мерчанта.
            await _service_wallet(session)
            invoice, _ = await billing.create_topup_invoice(
                session, merchant, self.PACKAGE
            )
            invoice.status = InvoiceStatus.PAID
            invoice.received_raw = invoice.amount_raw
            await session.commit()
            return merchant_id, invoice.id

    # --- Механизмы: проверяются детерминированно --------------------------

    async def test_without_a_lock_duplicates_really_appear(self, pg_factory) -> None:
        """Опасность настоящая: без блокировки два дубля вставляются.

        Тест намеренно фиксирует УЯЗВИМОЕ поведение — иначе непонятно, зачем
        вообще нужна блокировка. База сама по себе такую вставку не запрещает:
        у движения нет уникальности по паре «мерчант + счёт».
        """
        merchant_id, invoice_id = await self._pay_for_package(
            pg_factory, 771_001
        )

        def entry(mark: str) -> LedgerEntry:
            return LedgerEntry(
                merchant_id=merchant_id,
                kind=LedgerKind.TOPUP,
                amount_minor=self.PACKAGE.price_minor,
                currency="USDT",
                decimals=6,
                ref_invoice_id=invoice_id,
                description=f"проба {mark}",
            )

        async with pg_factory() as first, pg_factory() as second:
            await first.scalar(select(Invoice).where(Invoice.id == invoice_id))
            await second.scalar(select(Invoice).where(Invoice.id == invoice_id))
            first.add(entry("один"))
            await first.flush()
            second.add(entry("два"))
            await second.flush()
            await first.commit()
            await second.commit()

        rows = await self._entries(pg_factory, merchant_id, invoice_id)
        assert len(rows) == 2, "база неожиданно запретила дубль сама"

    async def test_row_lock_stops_the_second_transaction(self, pg_factory) -> None:
        """Блокировка строки действительно останавливает вторую транзакцию.

        Проверка не через время ответа, а через невозможность ответить:
        вторая транзакция обязана ждать освобождения строки. Если бы
        `FOR UPDATE` не работал, она ответила бы мгновенно, и тест упал бы
        на отсутствии таймаута.
        """
        _merchant_id, invoice_id = await self._pay_for_package(
            pg_factory, 771_002
        )

        async with pg_factory() as holder:
            await holder.scalar(
                select(Invoice).where(Invoice.id == invoice_id).with_for_update()
            )

            async def second() -> str:
                async with pg_factory() as other:
                    await asyncio.wait_for(
                        other.scalar(
                            select(Invoice)
                            .where(Invoice.id == invoice_id)
                            .with_for_update()
                        ),
                        timeout=3,
                    )
                    return "ответила сразу"

            with pytest.raises(TimeoutError):
                await second()
            await holder.rollback()

    async def test_unique_reference_rejects_the_second_insert(self, pg_factory) -> None:
        """Внешняя ссылка уникальна: второй платёж с тем же номером не пройдёт.

        На это опирается начисление по звёздам: номер платежа Telegram
        записывается во внешнюю ссылку, и повторная доставка события
        не может создать второе начисление.
        """
        merchant_id = await self._merchant_id(pg_factory, 771_003)

        def entry(mark: str) -> LedgerEntry:
            return LedgerEntry(
                merchant_id=merchant_id,
                kind=LedgerKind.TOPUP,
                amount_minor=self.PACKAGE.price_minor,
                currency="USDT",
                decimals=6,
                external_ref="stars:dup-check",
                description=f"проба {mark}",
            )

        async with pg_factory() as first:
            first.add(entry("один"))
            await first.flush()
            await first.commit()

        async with pg_factory() as second:
            second.add(entry("два"))
            with pytest.raises(IntegrityError):
                await second.flush()
            await second.rollback()

        async with pg_factory() as session:
            count = await session.scalar(
                select(func.count(LedgerEntry.id)).where(
                    LedgerEntry.external_ref == "stars:dup-check"
                )
            )
        assert count == 1

    async def test_confirm_really_takes_the_row_lock(self, pg_factory) -> None:
        """Сервис ОБЯЗАН брать блокировку — и это видно снаружи.

        Самый важный тест здесь. Предыдущие проверяют, что механизм
        в PostgreSQL есть, но не замечают, если сервис перестанет им
        пользоваться: сценарии «две одновременные проверки» проходят
        и без блокировки, если планировщик развёл транзакции.

        Здесь чужая транзакция держит строку счёта в режиме `FOR SHARE`,
        и вызов сервиса обязан встать в ожидание. Режим выбран не случайно:
        `FOR UPDATE` тут не годится, потому что сам по себе останавливает
        ВСТАВКУ движения — та берёт на счёт блокировку внешнего ключа,
        а она с `FOR UPDATE` несовместима. Такой тест проходил бы и при
        снятой защите: он ловил бы ограничение базы, а не работу сервиса.
        `FOR SHARE` с вставкой по ключу совместима, а с `FOR UPDATE` — нет,
        поэтому ожидание возникает ровно из-за блокировки в сервисе.
        """
        merchant_id, invoice_id = await self._pay_for_package(
            pg_factory, 771_004
        )

        async with pg_factory() as holder:
            await holder.scalar(
                select(Invoice)
                .where(Invoice.id == invoice_id)
                .with_for_update(read=True)
            )

            async def via_service() -> str:
                async with pg_factory() as session:
                    merchant = await session.get(Merchant, merchant_id)
                    try:
                        await billing.confirm_topup(session, merchant, self.PACKAGE)
                        return "прошло без ожидания"
                    finally:
                        try:
                            await session.rollback()
                        except Exception:  # noqa: BLE001 — отменённый запрос
                            pass

            with pytest.raises(TimeoutError):
                await asyncio.wait_for(via_service(), timeout=5)
            await holder.rollback()

    # --- Сценарии целиком: исход, но не доказательство блокировки ---------

    async def test_stars_payment_credits_once(self, pg_factory) -> None:
        """Две одновременные доставки платежа — одно начисление.

        Сценарий целиком. Работу блокировки доказывает не он, а тесты
        механизмов выше: здесь исход зависит от планировщика.
        """
        merchant_id = await self._merchant_id(pg_factory, 770_001)
        package = self.PACKAGE

        async def action(session):  # noqa: ANN001
            merchant = await session.get(Merchant, merchant_id)
            await billing.grant_by_stars(
                session,
                merchant,
                package,
                charge_id="concurrent-stars",
                paid_stars=package.stars,
                currency="XTR",
            )

        results = await self._run_both(pg_factory, action)

        assert any(item == "сделано" for item in results), results
        rows = await self._entries(pg_factory, merchant_id)
        assert len(rows) == 1, "платёж зачтён дважды"
        assert rows[0].external_ref == "stars:concurrent-stars"

    async def test_two_confirmations_of_one_invoice_grant_once(self, pg_factory) -> None:
        """Две одновременные проверки одного счёта — одно начисление."""
        package = self.PACKAGE
        merchant_id, _invoice_id = await self._pay_for_package(
            pg_factory, 770_002
        )

        async def action(session):  # noqa: ANN001
            merchant = await session.get(Merchant, merchant_id)
            await billing.confirm_topup(session, merchant, package)

        results = await self._run_both(pg_factory, action)

        assert any(item == "сделано" for item in results), results
        rows = await self._entries(pg_factory, merchant_id)
        assert len(rows) == 1, "пакет начислен дважды"
        assert rows[0].amount_minor == package.price_minor

    async def test_business_income_is_recorded_once(self, pg_factory) -> None:
        """Два одновременных зачисления одного перевода — одна запись."""
        from invora.chains.base import TransferEvent
        from invora.services import vault

        event = TransferEvent(
            network="tron",
            contract=USDT_CONTRACT,
            from_address="TXFBqBbqJommqZf7BV8NNYzePh97UmJodJ",
            to_address=USDT_CONTRACT,
            amount_raw=1_000_000,
            tx_hash="cc" * 32,
            log_index=0,
            block_number=1,
        )

        async def attempt() -> str:
            async with pg_factory() as session:
                try:
                    await vault.credit_transfer(
                        session, event=event, label="Одновременность", admin_id=770_003
                    )
                    await session.commit()
                    return "сделано"
                except vault.AdminError as exc:
                    await session.rollback()
                    return f"отказано: {exc}"

        results = list(await asyncio.gather(attempt(), attempt()))

        assert any(item == "сделано" for item in results), results
        async with pg_factory() as session:
            rows = (
                await session.execute(
                    select(LedgerEntry).where(
                        LedgerEntry.external_ref == f"{event.tx_hash}:0"
                    )
                )
            ).scalars().all()
        assert len(rows) == 1, "доход бизнеса зачтён дважды"

    async def test_two_invoices_with_one_key_create_one(self, pg_factory) -> None:
        """Два одновременных запроса с одним ключом — один счёт.

        Раньше проигравший получал совет «не удалось подобрать свободную
        сумму», то есть искал бы проблему не там. Теперь он получает тот же
        счёт, что и победитель.
        """
        merchant_id = await self._merchant_id(pg_factory, 770_004)
        asset = Asset(network="tron", symbol="USDT", contract=USDT_CONTRACT, decimals=6)

        async with pg_factory() as session:
            merchant = await session.get(Merchant, merchant_id)
            wallet = await add_wallet(
                session,
                merchant,
                network="tron",
                asset_symbol="USDT",
                address=USDT_CONTRACT,
            )
            await session.commit()
            wallet_id = wallet.id

        async def attempt() -> str:
            async with pg_factory() as session:
                merchant = await session.get(Merchant, merchant_id)
                wallet = await session.get(Wallet, wallet_id)
                invoice, _allocation, _created = await create_invoice(
                    session,
                    merchant=merchant,
                    wallet=wallet,
                    asset=asset,
                    amount_base_raw=to_raw(Decimal("10"), 6),
                    confirmations_required=19,
                    ttl_seconds=1800,
                    tolerance_bps=100,
                    idempotency_key="concurrent-key",
                )
                await session.commit()
                return invoice.public_id

        first, second = await asyncio.gather(attempt(), attempt())

        assert first == second, "два запроса с одним ключом дали разные счета"
        async with pg_factory() as session:
            count = await session.scalar(
                text("SELECT count(*) FROM invoices WHERE idempotency_key = :key"),
                {"key": "concurrent-key"},
            )
        assert count == 1

    async def _entries(self, factory, merchant_id: int, invoice_id: int | None = None):  # noqa: ANN001, ANN202
        statement = select(LedgerEntry).where(LedgerEntry.merchant_id == merchant_id)
        if invoice_id is not None:
            statement = statement.where(LedgerEntry.ref_invoice_id == invoice_id)
        async with factory() as session:
            return list((await session.execute(statement)).scalars().all())
