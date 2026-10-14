"""Конфигурация Invora. Все параметры читаются из окружения с префиксом INVORA_."""

from __future__ import annotations

from functools import lru_cache
from typing import Annotated, Literal

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

TronNetwork = Literal["mainnet", "nile"]

# У Tron "solid" = 19 блоков (~57 секунд при 3 с на блок).
# 3-5 блоков из исходного плана недостаточно.
TRON_CONFIRMATIONS_DEFAULT = 19


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="INVORA_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    env: Literal["local", "staging", "production"] = "local"
    debug: bool = False
    log_level: str = "INFO"

    database_url: str = "sqlite+aiosqlite:///./.dev/invora.db"
    secret_key: str = ""

    telegram_bot_token: str = ""
    #: Имя бота без @ — для кнопки «Подключить» на лендинге.
    #: Пусто означает, что кнопка не показывается: выдумывать ссылку нельзя.
    telegram_bot_username: str = ""
    #: Текст предложения на лендинге. Вынесен в настройку, чтобы менять оффер
    #: без правки вёрстки и деплоя.
    landing_note: str = ""
    admin_telegram_ids: Annotated[list[int], NoDecode] = Field(default_factory=list)

    public_base_url: str = "http://127.0.0.1:8000"

    tron_network: TronNetwork = "mainnet"
    tron_rpc_urls: Annotated[list[str], NoDecode] = Field(
        default_factory=lambda: ["https://api.trongrid.io"]
    )
    trongrid_api_key: str = ""
    tron_confirmations: int = TRON_CONFIRMATIONS_DEFAULT

    # Тестовый TRC20-токен для сети Nile. В тестнете настоящего USDT нет,
    # поэтому контракт задаёт оператор — и только он, а не мерчант.
    # На mainnet значение игнорируется: реестр активов остаётся источником правды.
    tron_test_token_contract: str = ""
    tron_test_token_decimals: int = 6

    # BSC выключена по умолчанию: сеть появится в работе только после того,
    # как Tron проверен живым платежом. Пустой список = адаптер не создаётся.
    bsc_rpc_urls: Annotated[list[str], NoDecode] = Field(default_factory=list)
    bsc_confirmations: int = 15

    default_tolerance_bps: int = 100
    invoice_ttl_seconds: int = 1800

    # Сколько ждать после истечения инвойса с частичной оплатой, прежде чем
    # закрыть его. Деньги уже пришли, и мгновенно терять связь с ними нельзя.
    partial_grace_seconds: int = 86_400

    # --- Сканирование цепи ---
    # Пропуск самого свежего блока: он ещё может быть заменён.
    tron_safe_lag: int = 1
    # Потолок блоков за проход, чтобы догон после простоя не съел лимиты RPC.
    tron_max_blocks_per_pass: int = 50
    # Сколько блоков Tron читать одновременно.
    #
    # Помогает не всегда: узел сам ограничивает частоту, и когда ограничивает,
    # пачки не дают ничего (замерено: 1.04 блока/с в одном прогоне против 0.21
    # в другом). Настоящее решение — не читать каждый блок, а спрашивать
    # переводы по адресам; это запланировано. Значение оставлено настраиваемым,
    # потому что при нормальной задержке сети пачки всё же ускоряют догон.
    tron_concurrency: int = 8
    # Режим чтения переводов Tron: "address" (спрашивать переводы по адресам —
    # один запрос на мерчанта) или "block" (перебирать блоки).
    #
    # По умолчанию "address": при переборе блоков запросов столько же, сколько
    # блоков, и при большой задержке сети чтение не успевает за цепью — платежи
    # не находятся. Режим "address" требует TronGrid (путь /v1/...); если узел
    # его не поддерживает, адаптер сам переходит на "block" и пишет об этом.
    tron_scan_mode: str = "address"
    # На сколько блоков назад расширяется окно запроса в режиме "address".
    #
    # Индекс переводов по адресам наполняется с задержкой, а узел отдаёт блок
    # сразу. Без этого запаса перевод, появившийся в индексе после того, как
    # курсор прошёл его блок, не нашёлся бы НИКОГДА. 200 блоков — это около
    # десяти минут: повторная обработка безвредна (идемпотентность по паре
    # «хеш транзакции + индекс лога»), а запросов всё равно один на адрес.
    tron_address_overlap_blocks: int = 200
    # Насколько сильно матчер может отстать от вершины, прежде чем это станет
    # поводом для предупреждения в логе.
    matcher_lag_warn_blocks: int = 200
    # У EVM чтение идёт пачкой через eth_getLogs, поэтому проход шире.
    evm_safe_lag: int = 1
    evm_max_blocks_per_pass: int = 2_000
    # Сколько последних подтверждённых высот проверять на реорг.
    reorg_window_blocks: int = 20

    # --- Интервалы воркеров, секунды ---
    matcher_interval_seconds: int = 15
    confirmer_interval_seconds: int = 30
    delivery_interval_seconds: int = 5
    reaper_interval_seconds: int = 60
    notification_interval_seconds: int = 30

    # --- Уведомления мерчанту в Telegram ---
    # Базовый адрес Bot API вынесен в настройку: так его можно подменить
    # в тестах и при необходимости направить через прокси.
    telegram_api_base: str = "https://api.telegram.org"
    notification_max_attempts: int = 3

    webhook_timeout_seconds: float = 5.0
    webhook_max_attempts: int = 3
    webhook_response_max_bytes: int = 65536

    # --- Ограничение частоты запросов ---
    # На один API-ключ. Ограничение в памяти процесса, см. core/rate_limit.py.
    rate_limit_requests_per_minute: int = 120
    # Неудачные попытки авторизации с одного IP: перебор ключа должен быть
    # заметен и бесполезен. Обычный клиент не ошибается ключом постоянно.
    rate_limit_auth_failures_per_minute: int = 10

    # --- Режим разработки для вебхуков ---
    # Разрешает http и адреса локальной сети как цель вебхука. Нужен, чтобы
    # проверять доставку событий на приёмник в 127.0.0.1, не выводя его
    # в интернет. В проде ЗАПРЕЩЕНО — это проверяет core/preflight.py.
    webhook_allow_local_targets: bool = False

    @field_validator("admin_telegram_ids", mode="before")
    @classmethod
    def _split_admin_ids(cls, value: object) -> object:
        """Пустая строка, "" и "1,2,3" — всё должно работать без JSON."""
        if value is None or value == "":
            return []
        if isinstance(value, str):
            return [int(part) for part in value.replace(" ", "").split(",") if part]
        return value

    @field_validator("tron_rpc_urls", "bsc_rpc_urls", mode="before")
    @classmethod
    def _split_rpc_urls(cls, value: object) -> object:
        if value is None or value == "":
            return []
        if isinstance(value, str):
            return [part.strip() for part in value.split(",") if part.strip()]
        return value

    @field_validator("database_url", mode="before")
    @classmethod
    def _normalize_db_url(cls, value: object) -> object:
        """Amvera и прочие PaaS отдают DSN без указания асинхронного драйвера."""
        if isinstance(value, str):
            if value.startswith("postgres://"):
                return value.replace("postgres://", "postgresql+asyncpg://", 1)
            if value.startswith("postgresql://"):
                return value.replace("postgresql://", "postgresql+asyncpg://", 1)
        return value

    @property
    def is_production(self) -> bool:
        return self.env == "production"

    @property
    def is_sqlite(self) -> bool:
        return self.database_url.startswith("sqlite")

    @property
    def tron_primary_rpc(self) -> str:
        return self.tron_rpc_urls[0]

    @property
    def is_testnet_tron(self) -> bool:
        return self.tron_network != "mainnet"


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
