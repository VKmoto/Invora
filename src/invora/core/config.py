"""Конфигурация Invora. Все параметры читаются из окружения с префиксом INVORA_."""

from __future__ import annotations

import json
from decimal import Decimal
from functools import lru_cache
from typing import Annotated, Literal

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

from invora.core.tariffs import CURRENCY, DECIMALS, DEFAULT_PRICE_PER_INVOICE


def _list_from_env(raw: str) -> list[str]:
    """Разобрать список из значения переменной окружения.

    Переменная окружения — это ВСЕГДА строка, и требовать от неё JSON значит
    перекладывать на того, кто настраивает сервер, знание внутренностей
    pydantic. Проверено на живом развёртывании: значение
    `https://api.mainnet-beta.solana.com` без квадратных скобок уронило
    запуск приложения с `Input should be a valid list`, и приложение
    перезапускалось по кругу.

    Понимаются все три привычные формы записи:
        https://one                          → один адрес
        https://one,https://two              → список через запятую
        ["https://one", "https://two"]       → JSON (для тех, кто привык к нему)

    Форму JSON распознаём по ведущей скобке: адрес не может начинаться
    с `[`, поэтому путаницы не будет. Без этого случая значение в скобках
    разобралось бы по запятой, и кавычки со скобками попали бы внутрь
    адреса — то есть привело бы к неработающей ссылке вместо ошибки.
    """
    text = raw.strip()
    if not text:
        return []
    if text.startswith("["):
        try:
            parsed = json.loads(text)
        except json.JSONDecodeError:
            parsed = None
        if isinstance(parsed, list):
            return [str(item).strip() for item in parsed if str(item).strip()]
    return [part.strip() for part in text.split(",") if part.strip()]

TronNetwork = Literal["mainnet", "nile"]

# У Tron "solid" = 19 блоков. Блок с переводом считается первым подтверждением,
# поэтому порог наступает через 18 блоков поверх — около 54 секунд при 3 с на блок.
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
    #:
    #: Значение по умолчанию — НАШ бот: он один на весь сервис, в отличие
    #: от ботов мерчантов, поэтому его имя известно заранее и не является
    #: чужой настройкой. Пустая строка означает «имя неизвестно» — тогда
    #: кнопка ведёт к документации, а не в выдуманную ссылку.
    telegram_bot_username: str = "IamInvora_bot"
    #: Текст предложения на лендинге. Вынесен в настройку, чтобы менять оффер
    #: без правки вёрстки и деплоя.
    landing_note: str = ""
    admin_telegram_ids: Annotated[list[int], NoDecode] = Field(default_factory=list)

    #: Наши собственные адреса приёма оплаты за пакеты, через запятую:
    #: `tron:TX…,bsc:0x…`. Пусто означает, что оплата криптой не предлагается.
    #:
    #: Это НЕ кошельки мерчантов: сюда приходят деньги за наш сервис, и
    #: смешивать их в одном списке нельзя — иначе счёт за пакет и счёт
    #: за товар клиента оказались бы в одной куче.
    company_wallets: str = ""

    #: Публичный адрес сервиса. Используется в примерах документации API:
    #: без него в примерах стоял бы выдуманный домен, скопировать который
    #: некуда. На работу самого API не влияет.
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

    # --- Тариф ---
    # Цена одного счёта сверх бесплатного лимита, в USDT: 0.02 по умолчанию.
    #
    # ЗАЧЕМ В НАСТРОЙКЕ, А НЕ В КОДЕ. Цена — коммерческое решение: её меняют,
    # не выпуская новую версию, и на сервере она задаётся переменной
    # `INVORA_PRICE_PER_INVOICE`. ОДНА цифра на весь сервис: пакеты считаются
    # от неё формулой со скидками (core/tariffs.py), поэтому второй настройки
    # «цена пакета» нет и разойтись им не с чем.
    price_per_invoice: Decimal = DEFAULT_PRICE_PER_INVOICE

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

    # Узлы для БЛОЧНОГО чтения — отдельно от адресного, и это не украшение.
    #
    # Адресное чтение идёт методами TronGrid (`/v1/accounts/…`), а обычный
    # JSON-RPC узел их не поддерживает вовсе (404). Зато блочное чтение
    # (запрос на блок) такие узлы тянут без ключа и без суточной квоты —
    # именно она и упирается первой. Поэтому список разделён: адресный
    # ходит только к тому, кто умеет `/v1/accounts/…`, а блочный —
    # к тем, кто отдаёт блоки.
    #
    # Пусто = читать теми же узлами, что и всё остальное (прежнее поведение).
    tron_block_rpc_urls: Annotated[list[str], NoDecode] = Field(default_factory=list)
    # Сколько страниц ответа v1 читать на один адрес за проход.
    #
    # v1 отдаёт не больше 200 записей и продолжение в `meta.fingerprint`.
    # Пока продолжение не запрашивалось, всё, что не поместилось в первую
    # страницу, исчезало МОЛЧА: перевод есть в цепи, а счёт остаётся
    # неоплаченным. Проверено на живом узле: fingerprint — настоящий курсор,
    # страницы не пересекаются.
    #
    # 10 страниц это 2000 переводов на адрес за проход. Потолок нужен, чтобы
    # сбойный ответ не превратился в бесконечное чтение, и о его достижении
    # пишется предупреждение.
    tron_max_v1_pages: int = 10
    # На сколько блоков назад расширяется окно запроса в режиме "address".
    #
    # Индекс переводов по адресам наполняется с задержкой, а узел отдаёт блок
    # сразу. Без этого запаса перевод, появившийся в индексе после того, как
    # курсор прошёл его блок, не нашёлся бы НИКОГДА. 200 блоков — это около
    # десяти минут: повторная обработка безвредна (идемпотентность по паре
    # «хеш транзакции + индекс лога»), а запросов всё равно один на адрес.
    tron_address_overlap_blocks: int = 200
    # --- TON ---
    # Сеть включается только явно: пустой адрес = адаптер не создаётся.
    # Так TON не окажется «включённым» в интерфейсе, пока его никто не читает.
    ton_api_url: str = ""
    ton_api_key: str = ""
    # Отступ от вершины. В TON «высота» — это ВРЕМЯ мастерчейн-блока
    # в секундах, а не номер блока (см. docstring адаптера). Поэтому и отступ,
    # и потолок за проход здесь измеряются в секундах, а не в блоках.
    ton_safe_lag: int = 30
    # Час времени сети за проход: догон после простоя идёт крупными шагами.
    ton_max_seconds_per_pass: int = 3_600
    # На сколько секунд назад расширяется окно запроса.
    #
    # Индекс переводов TON наполняется с задержкой, а вершину мастерчейна
    # видно сразу. Без этого запаса перевод, попавший в индекс позже, чем
    # курсор прошёл его время, не нашёлся бы НИКОГДА. Повтор безопасен:
    # идемпотентность держится на паре (хеш транзакции, индекс лога).
    ton_overlap_seconds: int = 900
    # Сколько секунд должно пройти до подтверждения.
    #
    # Именно секунд, а не блоков: единица измерения здесь — время.
    #
    # 20 секунд — не осторожность, а осознанный выбор после проверки фактов.
    # В TON работает Catchain 2.0: финализация стала суБсекундной, интервал
    # блока упал с ~2.5 с до ~400 мс. То есть запас здесь двадцатикратный,
    # а прежние 60 секунд означали, что покупатель ждёт минуту ровно потому,
    # что мы не посмотрели цифры. Отдельно замечено: упавший перевод jetton
    # отсекается разбором (transaction_aborted), а не глубиной подтверждений.
    ton_confirmations_seconds: int = 20
    # --- Solana ---
    # Сеть включается только явной настройкой: пустой список = адаптер
    # не создаётся, и кошелёк Solana не появится в интерфейсе впустую.
    # Пример: https://api.mainnet-beta.solana.com,https://solana-rpc.publicnode.com
    solana_rpc_urls: Annotated[list[str], NoDecode] = Field(default_factory=list)
    # Единица измерения — СЛОТЫ. Solana выдаёт слот примерно каждые 400 мс,
    # то есть около двухсот тысяч слотов в сутки: перебирать их бессмысленно,
    # и переводы спрашиваются по адресам (как в TON и Tron).
    #
    # Отступ от вершины маленький намеренно: список подписей у адреса отдаётся
    # только по финализированным транзакциям, поэтому откатываться некуда.
    solana_safe_lag: int = 1
    # Потолок за проход — час слотов.
    solana_max_slots_per_pass: int = 9_000
    # Окно перечитывается назад: список подписей пополняется с задержкой.
    # 2000 слотов — около тринадцати минут.
    solana_overlap_slots: int = 2_000
    # Сколько слотов ждать до подтверждения.
    #
    # Данные и так приходят финализированными, поэтому глубина здесь скорее
    # фиксирует намерение, чем ждёт: к моменту появления транзакции в списке
    # подписей она обычно уже на 30+ слотов в прошлом.
    solana_confirmations: int = 32
    # Насколько сильно матчер может отстать от вершины, прежде чем это станет
    # поводом для предупреждения в логе.
    matcher_lag_warn_blocks: int = 200
    # Потолок чтения за проход, пока матчер догоняет вершину.
    #
    # Зачем больше обычного батча: после простоя разрыв измеряется тысячами
    # блоков, а пауза между проходами фиксированная. Пока воркер отстаёт,
    # читать шире и без паузы — единственный способ догнать цепь, не оставив
    # платежи ненайденными на часы. Проверено на живой цепи: отставание
    # в 7500 блоков закрывается минутами, а не часами.
    matcher_catch_up_blocks: int = 500
    # Предел, дальше которого догонять курсор бессмысленно.
    #
    # ЗАЧЕМ. Инвойс живёт минуты, максимум часы. Платёж по давно истёкшему
    # счёту всё равно не будет зачтён, а сканирование этого периода стоит
    # времени — и стоит дорого: догон идёт фиксированными порциями, поэтому
    # курсор, отставший на миллионы единиц, догоняется СУТКАМИ, и всё это
    # время платежи находятся с задержкой в эти же сутки. Именно так и вышло
    # на живом развёртывании: курсор стоял на высоте 17-месячной давности,
    # разрыв 15,3 млн блоков, догон — около 42 часов, и приложение при этом
    # выглядело совершенно здоровым.
    #
    # Если разрыв больше предела, курсор подтягивается к вершине, а в лог
    # идёт предупреждение с числом пропущенных единиц. Молча пропускать
    # нельзя: это потеря платежей, пусть и по счётам, которых уже нет.
    #
    # Единицы у сетей разные (блоки, секунды, слоты), но 172 800 даёт
    # от 20 часов на Solana до 6 суток на Tron — в любом случае на порядки
    # больше времени жизни счёта, поэтому значение общее для всех сетей.
    # Ноль отключает подтягивание.
    matcher_max_lookback_blocks: int = 172_800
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
            return [int(part) for part in _list_from_env(value)]
        return value

    @field_validator(
        "tron_rpc_urls",
        "tron_block_rpc_urls",
        "bsc_rpc_urls",
        "solana_rpc_urls",
        mode="before",
    )
    @classmethod
    def _split_rpc_urls(cls, value: object) -> object:
        if value is None or value == "":
            return []
        if isinstance(value, str):
            return _list_from_env(value)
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

    @field_validator("price_per_invoice", mode="before")
    @classmethod
    def _parse_price(cls, value: object) -> object:
        """Принять и «0.02», и «0,02», и пустое значение.

        Запятая — привычный разделитель в русской записи числа, и настройка
        с ней не должна выглядеть как опечатка сервера. Пустое значение
        означает «как в коде»: незаполненная переменная не повод не запуститься.
        """
        if isinstance(value, str):
            text = value.strip().replace(",", ".")
            return text or DEFAULT_PRICE_PER_INVOICE
        return value

    @field_validator("price_per_invoice")
    @classmethod
    def _price_must_be_usable(cls, value: Decimal) -> Decimal:
        """Отказать в цене, которую нельзя выразить счётом.

        Ноль или минус означали бы бесплатный сервис, а цена мельче младшего
        разряда баланса — округление до нуля. И то и другое обнаружилось бы
        по выручке, то есть поздно, поэтому отказ на старте — как у остальных
        опасных настроек.
        """
        if value <= 0:
            raise ValueError("цена счёта должна быть больше нуля")
        # Проверяется ВЫРАЗИМОСТЬ цены в младших разрядах, а не число знаков
        # в записи: «0.0200000000» — та же цена, что «0.02», и отказывать
        # в ней незачем.
        scaled = value.scaleb(DECIMALS)
        if scaled != scaled.to_integral_value():
            raise ValueError(
                f"цена счёта мельче 0.000001 {CURRENCY}: "
                f"в младших разрядах баланса она не выражается"
            )
        return value

    @property
    def is_production(self) -> bool:
        return self.env == "production"

    @property
    def is_sqlite(self) -> bool:
        return self.database_url.startswith("sqlite")

    @property
    def company_wallet_map(self) -> dict[str, str]:
        """Наши адреса приёма оплаты за пакеты: сеть → адрес.

        Формат настройки — `tron:TX…,bsc:0x…`. Разбор терпим к пробелам и
        к мусору: одна опечатка в списке не должна ронять запуск сервиса,
        она должна просто не дать предложить оплату в этой сети.
        """
        result: dict[str, str] = {}
        for chunk in (self.company_wallets or "").split(","):
            part = chunk.strip()
            if not part or ":" not in part:
                continue
            network, address = part.split(":", 1)
            network = network.strip().lower()
            address = address.strip()
            if network and address:
                result[network] = address
        return result

    @property
    def tron_primary_rpc(self) -> str:
        return self.tron_rpc_urls[0]

    @property
    def is_testnet_tron(self) -> bool:
        return self.tron_network != "mainnet"


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
