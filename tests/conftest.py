"""Общие фикстуры тестов: изолированная in-memory БД на каждый тест."""

from __future__ import annotations

import secrets
import shutil
from collections.abc import AsyncIterator, Callable, Iterator
from dataclasses import dataclass
from pathlib import Path

import httpx
import pytest
import pytest_asyncio
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

# Изоляция от локального .env ДО импорта приложения: `create_app()` читает
# настройки уже при импорте модуля, и патч, применённый после, опоздает —
# в тесты попадут боевой DSN и секреты из .env разработчика.
from invora.core.config import Settings, get_settings  # noqa: E402

Settings.model_config["env_file"] = None
get_settings.cache_clear()

from invora.api.app import create_app  # noqa: E402
from invora.chains.base import ChainError, RangeResult, TransferEvent  # noqa: E402
from invora.core.assets import REGISTRY  # noqa: E402
from invora.core.money import Asset  # noqa: E402
from invora.core.security import (  # noqa: E402
    IssuedApiKey,
    SecretBox,
    generate_webhook_secret,
)
from invora.db.models import ApiKey, Merchant, Plan, Wallet, WalletMode  # noqa: E402
from invora.db.session import (  # noqa: E402
    build_engine,
    build_session_factory,
    init_models,
)

#: Ключ шифрования для тестов. Генерируется, а не хранится константой:
#: в репозитории не должно быть даже тестовых секретов, которые легко
#: скопировать в прод по невнимательности.
TEST_SECRET_KEY = SecretBox.generate_key()


@pytest.fixture
def scratch_dir() -> Iterator[Path]:
    """Каталог для временных файлов теста внутри проекта.

    Не `tmp_path`, и это осознанно. Базовый временный каталог pytest
    (`.dev/tmp/pytest-of-<пользователь>`) в этом окружении может остаться
    от прошлых прогонов с чужими правами: создание вложенного каталога тогда
    падает с «отказано в доступе», и тест не доходит до того, что проверяет.
    Своя папка создаётся заново и убирается за собой, поэтому проверка
    зависит от кода, а не от прав на унаследованный каталог.
    """
    path = Path(__file__).resolve().parents[1] / ".dev" / "scratch"
    shutil.rmtree(path, ignore_errors=True)
    path.mkdir(parents=True, exist_ok=True)
    yield path
    shutil.rmtree(path, ignore_errors=True)


@pytest.fixture(autouse=True)
def reset_bot_ui_state() -> None:
    """Забыть экраны и служебные реплики между тестами.

    Эти словари живут в памяти процесса (на Amvera процесс один — так и надо),
    поэтому без сброса один тест влиял бы на другой: бот «правил» бы экран,
    зарегистрированный предыдущим тестом, и сообщение просто не отправлялось.
    Проверено: два теста падали именно так.
    """
    from invora.bot import ui

    ui.reset_transient_tracking()
    yield
    ui.reset_transient_tracking()


@pytest.fixture
def unverified_asset() -> Asset:
    """Актив, которого нет среди подтверждённых.

    Раньше роль такого актива играл TON-jetton: он лежал в реестре, но
    непроверенным. Когда TON подтвердили, три теста «непроверенный актив
    отклоняется» остались без примера и упали — то есть правило проверялось
    через конкретный актив, а не само по себе.

    Теперь пример создаётся здесь: правило остаётся проверяемым независимо
    от того, какие сети уже подтверждены.
    """
    asset = Asset(network="ton", symbol="TST", contract="0:" + "ab" * 32, decimals=6)
    REGISTRY[(asset.network, asset.symbol)] = asset
    try:
        yield asset
    finally:
        REGISTRY.pop((asset.network, asset.symbol), None)


@pytest.fixture(autouse=True)
def valid_configuration(monkeypatch):
    """Рабочая конфигурация для всех тестов.

    Приложение отказывается стартовать без ключа шифрования и на SQLite
    в проде — и это правильно. Но тестам нужен рабочий старт, поэтому
    минимально валидные значения подставляются всем сразу: иначе каждый
    тест, поднимающий приложение, пришлось бы обвязывать одинаково.

    База — в памяти, чтобы тесты не оставляли файлов.
    """
    monkeypatch.setenv("INVORA_SECRET_KEY", TEST_SECRET_KEY)
    monkeypatch.setenv("INVORA_DATABASE_URL", "sqlite+aiosqlite:///:memory:")
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()

# Канонический контракт USDT TRC20 — одновременно валидный адрес Tron.
USDT_CONTRACT = "TR7NHqjeKQxGTCi8q8ZY4pL8otSzgjLj6t"
PAYER_ADDRESS = "TXFBqBbqJommqZf7BV8NNYzePh97UmJodJ"
WEBHOOK_URL = "https://bot.example.com/invora/webhook"


@pytest.fixture
def usdt() -> Asset:
    return Asset(network="tron", symbol="USDT", contract=USDT_CONTRACT, decimals=6)


@pytest_asyncio.fixture
async def engine():
    """In-memory SQLite. StaticPool внутри build_engine обязателен: без него
    каждое соединение получило бы собственную пустую базу."""
    instance = build_engine("sqlite+aiosqlite:///:memory:")
    await init_models(instance)
    try:
        yield instance
    finally:
        await instance.dispose()


@pytest_asyncio.fixture
async def session(engine) -> AsyncIterator:
    factory = build_session_factory(engine)
    async with factory() as active:
        yield active


@pytest_asyncio.fixture
async def session_factory(engine):
    """Фабрика сессий для воркеров.

    Воркеры открывают собственные сессии, поэтому тесты с ними не должны
    держать параллельно открытую сессию из фикстуры `session`: на in-memory
    SQLite с StaticPool все сессии делят одно соединение.
    """
    return build_session_factory(engine)


@pytest_asyncio.fixture
async def merchant(session) -> Merchant:
    instance = Merchant(telegram_id=100_500, title="Тестовый бот")
    session.add(instance)
    await session.flush()
    return instance


@pytest_asyncio.fixture
async def wallet(session, merchant) -> Wallet:
    instance = Wallet(
        merchant_id=merchant.id,
        network="tron",
        asset="USDT",
        address=USDT_CONTRACT,
        address_norm=USDT_CONTRACT,
        mode=WalletMode.AMOUNT,
    )
    session.add(instance)
    await session.flush()
    return instance


@pytest.fixture
def make_transfer() -> Callable[..., TransferEvent]:
    def _make(
        amount_raw: int,
        *,
        to_address: str = USDT_CONTRACT,
        contract: str = USDT_CONTRACT,
        tx_hash: str | None = None,
        log_index: int = 0,
        block_number: int = 100,
        comment: str | None = None,
    ) -> TransferEvent:
        return TransferEvent(
            network="tron",
            contract=contract,
            from_address=PAYER_ADDRESS,
            to_address=to_address,
            amount_raw=amount_raw,
            tx_hash=tx_hash or secrets.token_hex(32),
            log_index=log_index,
            block_number=block_number,
            comment=comment,
        )

    return _make


@pytest.fixture
def secret_box() -> SecretBox:
    return SecretBox(SecretBox.generate_key())


@pytest.fixture
def settings() -> Settings:
    """Настройки для одного теста.

    Отдельный экземпляр, а не общий кешированный: тесты меняют поля вроде
    `manual_invoice_limit` и `tron_confirmations`, и общий объект протёк бы
    из теста в тест.
    """
    return Settings(secret_key=SecretBox.generate_key())


@pytest.fixture
def webhook_secret() -> str:
    return generate_webhook_secret()


@pytest.fixture
def client():
    """Клиент с запущенным приложением — для страниц и служебных адресов.

    Контекстный менеджер обязателен: без него не выполняется lifespan,
    и приложение остаётся без фабрики сессий — проверка «API требует ключ»
    упала бы пятисоткой вместо 401.
    """
    from fastapi.testclient import TestClient

    from invora.api.app import create_app

    with TestClient(create_app()) as test_client:
        yield test_client


@pytest_asyncio.fixture
async def merchant_with_webhook(session, merchant, secret_box, webhook_secret):
    """Мерчант с настроенным вебхуком: URL и зашифрованный секрет."""
    merchant.webhook_url = WEBHOOK_URL
    merchant.webhook_secret_enc = secret_box.encrypt(webhook_secret)
    await session.flush()
    return merchant, webhook_secret


class FakeTronClient:
    """Подмена адаптера Tron: без сети, без задержек, с управляемыми сбоями.

    Повторяет семантику `TronClient.transfers_in_range`: читает блоки по одному
    и сообщает последний реально прочитанный блок, а не запрошенный.
    """

    network = "tron"

    def __init__(
        self,
        *,
        latest: int = 100,
        blocks: dict[int, list[TransferEvent]] | None = None,
        hashes: dict[int, str] | None = None,
        fail_blocks: set[int] | None = None,
    ) -> None:
        self.latest = latest
        self.blocks = blocks or {}
        self.hashes = hashes or {}
        self.fail_blocks = fail_blocks or set()
        self.requested_blocks: list[int] = []
        self.requested_hashes: list[int] = []
        self.requested_addresses: list[set[str]] = []

    async def latest_block(self) -> int:
        return self.latest

    async def block_hash(self, block_number: int) -> str | None:
        self.requested_hashes.append(block_number)
        if block_number in self.fail_blocks:
            raise ChainError(f"сбой получения хеша блока {block_number}")
        return self.hashes.get(block_number, f"hash-{block_number}")

    async def transfers_in_range(
        self, from_block: int, to_block: int, addresses: set[str] | frozenset[str]
    ) -> RangeResult:
        self.requested_addresses.append(set(addresses))
        if not addresses:
            return RangeResult(last_block=from_block - 1, complete=True)

        events: list[TransferEvent] = []
        last_block = from_block - 1
        for number in range(from_block, to_block + 1):
            self.requested_blocks.append(number)
            if number in self.fail_blocks:
                return RangeResult(
                    events=events,
                    last_block=last_block,
                    complete=False,
                    error=f"сбой чтения блока {number}",
                )
            last_block = number
            events.extend(
                event for event in self.blocks.get(number, []) if event.to_address in addresses
            )
        return RangeResult(events=events, last_block=last_block, complete=True)


@pytest.fixture
def fake_tron() -> Callable[..., FakeTronClient]:
    def _make(**kwargs) -> FakeTronClient:
        return FakeTronClient(**kwargs)

    return _make


@dataclass
class ApiHarness:
    """Поднятое приложение API с заведённым мерчантом и рабочим ключом."""

    client: httpx.AsyncClient
    api_key: str
    session_factory: async_sessionmaker[AsyncSession]
    merchant_id: int
    app: object

    @property
    def auth(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.api_key}"}


@pytest_asyncio.fixture
async def api() -> AsyncIterator[ApiHarness]:
    """Приложение через ASGITransport: реальный сервер и порт не нужны.

    Lifespan при этом не выполняется, поэтому состояние приложения
    заполняется вручную.
    """
    engine = build_engine("sqlite+aiosqlite:///:memory:")
    await init_models(engine)
    factory = build_session_factory(engine)

    issued = IssuedApiKey.generate()
    async with factory() as session:
        merchant = Merchant(telegram_id=777_001, title="Бот для тестов", plan=Plan.FREE)
        session.add(merchant)
        await session.flush()
        session.add(
            Wallet(
                merchant_id=merchant.id,
                network="tron",
                asset="USDT",
                address=USDT_CONTRACT,
                address_norm=USDT_CONTRACT,
                mode=WalletMode.AMOUNT,
            )
        )
        session.add(
            ApiKey(
                merchant_id=merchant.id,
                prefix=issued.prefix,
                key_hash=issued.key_hash,
                label="тестовый",
            )
        )
        await session.commit()
        merchant_id = merchant.id

    app = create_app()
    app.state.settings = get_settings()
    app.state.engine = engine
    app.state.session_factory = factory

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://invora.test") as client:
        try:
            yield ApiHarness(
                client=client,
                api_key=issued.full_key,
                session_factory=factory,
                merchant_id=merchant_id,
                app=app,
            )
        finally:
            await engine.dispose()
