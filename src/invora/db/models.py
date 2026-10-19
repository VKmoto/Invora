"""Схема БД Invora.

Инварианты, которые нельзя нарушать:
  * все денежные величины — целые в младшей единице токена (BigInteger),
    никаких float и Numeric с плавающей точкой;
  * уникальность активной суммы на кошелёк обеспечивается ЧАСТИЧНЫМ индексом —
    это и есть механизм атрибуции платежа из §2 архитектуры;
  * уникальность платежа — пара (tx_hash, log_index), потому что одна
    транзакция может содержать несколько Transfer-логов.

Схема переносима между PostgreSQL (прод) и SQLite (локально и тесты):
ENUM-ы хранятся строками, частичные индексы поддержаны обоими диалектами.
"""

from __future__ import annotations

import enum
import secrets
from datetime import datetime, timezone

import sqlalchemy as sa
from sqlalchemy import BigInteger, DateTime, ForeignKey, Index, Integer, String, Text
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

# --- Перечисления -----------------------------------------------------------


class MerchantStatus(str, enum.Enum):
    #: Заявка ждёт решения владельца сервиса. Первое состояние нового
    #: мерчанта: доступ открывает человек, а не регистрация, — это защита
    #: от криминальных потоков, и она стоит на входе (см. `get_or_create_merchant`).
    PENDING = "pending"
    #: Заявку отклонили с причиной. ОТДЕЛЬНОЕ состояние, а не «приостановлен»,
    #: по одной причине: отклонённый может исправить заявку и отправить её
    #: заново, а приостановленный — нет. Слить их значило бы либо отнять
    #: у человека возможность исправиться, либо пустить на паузу того, кого
    #: остановил владелец, — а это разные вещи и разные следствия.
    REJECTED = "rejected"
    ACTIVE = "active"
    SUSPENDED = "suspended"
    BLOCKED = "blocked"


class WatchedKind(str, enum.Enum):
    """Зачем владелец сервиса следит за адресом.

    Разделение не косметическое: «наши» адреса — это деньги бизнеса, и к ним
    и относится управление балансом. Адреса мерчантов нужны для разбора,
    и средства на них нам не принадлежат.
    """

    OURS = "ours"
    MERCHANT = "merchant"
    OTHER = "other"


class Plan(str, enum.Enum):
    FREE = "free"
    STARTER = "starter"
    PRO = "pro"


class WalletMode(str, enum.Enum):
    """Способ атрибуции платежа (см. docs/ARCHITECTURE.md §2)."""

    AMOUNT = "amount"  # MVP: уникальный хвост суммы на статичный адрес
    HD = "hd"  # v2: отдельный адрес на инвойс из xpub


class InvoiceStatus(str, enum.Enum):
    PENDING = "pending"
    PARTIAL = "partial"
    CONFIRMING = "confirming"
    PAID = "paid"
    EXPIRED = "expired"
    CANCELLED = "cancelled"


#: Статусы, при которых хвост суммы считается занятым.
ACTIVE_INVOICE_STATUSES = (
    InvoiceStatus.PENDING.value,
    InvoiceStatus.PARTIAL.value,
    InvoiceStatus.CONFIRMING.value,
)


class TransactionStatus(str, enum.Enum):
    DETECTED = "detected"
    CONFIRMING = "confirming"
    CONFIRMED = "confirmed"
    REORGED = "reorged"


class LedgerKind(str, enum.Enum):
    TOPUP = "topup"
    CHARGE = "charge"
    REFUND = "refund"
    BONUS = "bonus"


class DeliveryStatus(str, enum.Enum):
    PENDING = "pending"
    DELIVERED = "delivered"
    FAILED = "failed"


class NotificationStatus(str, enum.Enum):
    PENDING = "pending"
    SENT = "sent"
    FAILED = "failed"


def _pk_type() -> sa.types.TypeEngine:
    """BIGINT с автоинкрементом, но INTEGER на SQLite.

    SQLite не умеет автоинкремент для BIGINT PRIMARY KEY, поэтому нужен variant.
    """
    return BigInteger().with_variant(Integer, "sqlite")


def _enum(enum_cls: type[enum.Enum], name: str) -> sa.Enum:
    """ENUM строкой, а не нативным типом — ради переносимости на SQLite.

    `values_callable` обязателен: без него SQLAlchemy пишет в БД ИМЕНА членов
    (`PENDING`), а не значения (`pending`). Тогда предикаты частичных индексов
    и сырой SQL сравнивают не с тем, что реально лежит в колонке, и уникальность
    активной суммы перестаёт работать — молча, что хуже всего.
    """
    return sa.Enum(
        enum_cls,
        name=name,
        native_enum=False,
        length=32,
        validate_strings=True,
        values_callable=lambda cls: [member.value for member in cls],
    )


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def new_public_id() -> str:
    """Публичный идентификатор: не раскрывает объём бизнеса, в отличие от счётчика."""
    return secrets.token_urlsafe(16)


class Base(DeclarativeBase):
    pass


class RawAmount(sa.TypeDecorator):
    """Целое число в младших единицах токена.

    `BigInteger` здесь не годится, и это не придирка: у BSC-USD 18 знаков,
    поэтому 10 токенов — это 10^19, что больше предела знакового 64-битного
    целого (9.22·10^18). На PostgreSQL `BIGINT` упал бы с переполнением,
    а SQLite молча перевёл бы значение в REAL и потерял точность — то есть
    деньги поехали бы без единой ошибки в логах.

    Поэтому: на PostgreSQL `NUMERIC(38,0)` (точно), на SQLite — строка
    (SQLite не умеет ни произвольную точность, ни 128-битные целые).
    Наружу значение всегда выходит обычным `int`.
    """

    impl = sa.Numeric(38, 0)
    cache_ok = True

    def load_dialect_impl(self, dialect: sa.Dialect):
        if dialect.name == "sqlite":
            return dialect.type_descriptor(String(64))
        return dialect.type_descriptor(sa.Numeric(38, 0))

    def process_bind_param(self, value, dialect: sa.Dialect):  # noqa: ARG002
        if value is None:
            return None
        if isinstance(value, bool) or not isinstance(value, int):
            raise TypeError(f"денежная величина должна быть int, получено {type(value)!r}")
        # На SQLite строка — единственный способ не потерять точность.
        return str(value) if dialect.name == "sqlite" else value

    def process_result_value(self, value, dialect: sa.Dialect):  # noqa: ARG002
        if value is None:
            return None
        return int(value)


class UtcDateTime(sa.TypeDecorator):
    """DateTime, который всегда возвращает aware-UTC — на любом диалекте.

    SQLite не хранит зону времени, поэтому после чтения `datetime` выходил
    наивным, а `utcnow()` — aware, и сравнение падало с TypeError. Прод работает
    на PostgreSQL, а разработка и тесты — на SQLite, поэтому расхождение обязано
    закрываться типом, а не аккуратностью в каждом месте, где сравниваются даты.
    """

    impl = DateTime(timezone=True)
    cache_ok = True

    def process_bind_param(self, value: datetime | None, dialect) -> datetime | None:  # noqa: ARG002
        if value is None:
            return None
        if value.tzinfo is None:
            return value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc)

    def process_result_value(self, value: datetime | None, dialect) -> datetime | None:  # noqa: ARG002
        if value is None:
            return None
        if value.tzinfo is None:
            return value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc)


class TimestampMixin:
    created_at: Mapped[datetime] = mapped_column(
        UtcDateTime, default=utcnow, server_default=sa.func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        UtcDateTime,
        default=utcnow,
        onupdate=utcnow,
        server_default=sa.func.now(),
        nullable=False,
    )


# --- Мерчант и доступы ------------------------------------------------------


class Merchant(TimestampMixin, Base):
    __tablename__ = "merchants"

    id: Mapped[int] = mapped_column(_pk_type(), primary_key=True, autoincrement=True)
    telegram_id: Mapped[int] = mapped_column(BigInteger, unique=True, index=True, nullable=False)
    #: Заявка на проверку. Владелец одобряет не «мерчанта #5», а конкретный
    #: поток: что продаётся, куда ведёт бот и как выглядят платежи. Без этих
    #: полей модерация превращается в решение наугад. Все nullable: у
    #: существующих мерчантов заявок нет, и требовать её задним числом нельзя.
    application_what: Mapped[str | None] = mapped_column(String(500), nullable=True)
    application_link: Mapped[str | None] = mapped_column(String(300), nullable=True)
    application_flow: Mapped[str | None] = mapped_column(Text, nullable=True)
    #: Время отправки заявки. Тип — `UtcDateTime`, а не обычный `DateTime`:
    #: SQLite не хранит зону времени, и без этого типа значение возвращалось
    #: без зоны, а сравнение «сейчас» с ним падало TypeError. То есть повторная
    #: отправка заявки отвечала бы «внутренняя ошибка» вместо «подождите
    #: сутки». Ошибка невидима в проверках, которые держат объект в той же
    #: сессии: до перезагрузки из базы значение ещё с зоной.
    application_at: Mapped[datetime | None] = mapped_column(UtcDateTime, nullable=True)
    #: Причина последнего отказа. Хранится затем, что решение модерации —
    #: не разовое сообщение в чате, которое человек пролистает и потеряет:
    #: заявку правят, глядя именно на неё. Живёт до следующего решения
    #: (одобрение её стирает): «отклонён за одно, одобрен после другого» —
    #: это два разных решения, и старая причина к новому отношения не имеет.
    application_reject_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    title: Mapped[str | None] = mapped_column(String(255))
    webhook_url: Mapped[str | None] = mapped_column(String(2048))
    #: Зашифрованный webhook-секрет (Fernet). В открытом виде не хранится никогда.
    webhook_secret_enc: Mapped[str | None] = mapped_column(Text)
    status: Mapped[MerchantStatus] = mapped_column(
        _enum(MerchantStatus, "merchant_status"), default=MerchantStatus.ACTIVE, nullable=False
    )
    plan: Mapped[Plan] = mapped_column(_enum(Plan, "plan"), default=Plan.FREE, nullable=False)

    #: Язык интерфейса мерчанта: `ru` или `en`.
    #:
    #: Хранится затем, что часть сообщений мерчанту отправляют ВОРКЕРЫ, а не
    #: бот: уведомления о платежах рождаются в фоновом цикле, где нет апдейта
    #: Telegram и, значит, неоткуда взять язык клиента. Бот запоминает язык при
    #: первом же обращении, а воркер читает его отсюда.
    #:
    #: Пустое значение — законное состояние: мерчант ещё не писал боту (например,
    #: отправил платёж, не открыв бота). Тогда используется английский: русский
    #: по догадке показывать нельзя, а международный вариант нейтрален.
    language: Mapped[str | None] = mapped_column(String(8))

    api_keys: Mapped[list[ApiKey]] = relationship(back_populates="merchant")
    wallets: Mapped[list[Wallet]] = relationship(back_populates="merchant")


class ApiKey(Base):
    """API-ключ. Полный ключ существует только в момент выпуска."""

    __tablename__ = "api_keys"

    id: Mapped[int] = mapped_column(_pk_type(), primary_key=True, autoincrement=True)
    merchant_id: Mapped[int] = mapped_column(
        ForeignKey("merchants.id", ondelete="CASCADE"), index=True, nullable=False
    )
    prefix: Mapped[str] = mapped_column(String(32), index=True, nullable=False)
    key_hash: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    label: Mapped[str | None] = mapped_column(String(64))
    last_used_at: Mapped[datetime | None] = mapped_column(UtcDateTime)
    revoked_at: Mapped[datetime | None] = mapped_column(UtcDateTime)
    created_at: Mapped[datetime] = mapped_column(
        UtcDateTime, default=utcnow, server_default=sa.func.now(), nullable=False
    )

    merchant: Mapped[Merchant] = relationship(back_populates="api_keys")


class Wallet(TimestampMixin, Base):
    """Кошелёк мерчанта. Приватные ключи и seed мы не храним никогда."""

    __tablename__ = "wallets"

    id: Mapped[int] = mapped_column(_pk_type(), primary_key=True, autoincrement=True)
    merchant_id: Mapped[int] = mapped_column(
        ForeignKey("merchants.id", ondelete="CASCADE"), index=True, nullable=False
    )
    network: Mapped[str] = mapped_column(String(32), nullable=False)
    asset: Mapped[str] = mapped_column(String(32), nullable=False)
    #: Адрес в той форме, в которой его дал мерчант (для показа).
    address: Mapped[str] = mapped_column(String(128), nullable=False)
    #: Каноническая форма — только по ней идёт сопоставление платежей.
    address_norm: Mapped[str] = mapped_column(String(128), nullable=False)
    mode: Mapped[WalletMode] = mapped_column(
        _enum(WalletMode, "wallet_mode"), default=WalletMode.AMOUNT, nullable=False
    )
    #: Только ПУБЛИЧНАЯ часть HD-кошелька, и только зашифрованная.
    xpub_enc: Mapped[str | None] = mapped_column(Text)
    is_active: Mapped[bool] = mapped_column(default=True, nullable=False)

    merchant: Mapped[Merchant] = relationship(back_populates="wallets")

    __table_args__ = (
        sa.UniqueConstraint(
            "merchant_id", "network", "asset", "address_norm", name="uq_wallet_address"
        ),
    )


# --- Инвойсы и платежи ------------------------------------------------------


class Invoice(TimestampMixin, Base):
    __tablename__ = "invoices"

    id: Mapped[int] = mapped_column(_pk_type(), primary_key=True, autoincrement=True)
    public_id: Mapped[str] = mapped_column(
        String(32), unique=True, index=True, default=new_public_id, nullable=False
    )
    merchant_id: Mapped[int] = mapped_column(
        ForeignKey("merchants.id", ondelete="RESTRICT"), index=True, nullable=False
    )
    wallet_id: Mapped[int] = mapped_column(
        ForeignKey("wallets.id", ondelete="RESTRICT"), index=True, nullable=False
    )

    network: Mapped[str] = mapped_column(String(32), nullable=False)
    asset: Mapped[str] = mapped_column(String(32), nullable=False)
    contract: Mapped[str] = mapped_column(String(128), nullable=False)
    decimals: Mapped[int] = mapped_column(Integer, nullable=False)

    #: Сумма к оплате = amount_base_raw + tail * tail_unit(decimals).
    #: Именно её видит плательщик. Сравнение идёт ТОЛЬКО по ней.
    amount_raw: Mapped[int] = mapped_column(RawAmount, nullable=False)
    #: Сумма без хвоста — то, что просил мерчант. Нужна для отчётности.
    amount_base_raw: Mapped[int] = mapped_column(RawAmount, nullable=False)
    tail: Mapped[int] = mapped_column(Integer, nullable=False)

    currency_fiat: Mapped[str | None] = mapped_column(String(8))
    amount_fiat: Mapped[int | None] = mapped_column(RawAmount)

    status: Mapped[InvoiceStatus] = mapped_column(
        _enum(InvoiceStatus, "invoice_status"),
        default=InvoiceStatus.PENDING,
        index=True,
        nullable=False,
    )
    tolerance_bps: Mapped[int] = mapped_column(Integer, default=100, nullable=False)
    confirmations_required: Mapped[int] = mapped_column(Integer, default=19, nullable=False)

    #: Накоплено по всем связанным переводам.
    received_raw: Mapped[int] = mapped_column(RawAmount, default=0, nullable=False)
    overpaid_raw: Mapped[int] = mapped_column(RawAmount, default=0, nullable=False)

    idempotency_key: Mapped[str | None] = mapped_column(String(128))

    #: Откуда счёт пришёл: `api`, `bot` (выставлен вручную из меню мерчанта),
    #: `bot_test` (тестовый платёж), `topup` (наш счёт на оплату пакета).
    #:
    #: Зачем отдельным полем, а не догадкой по ключу идемпотентности: по нему
    #: считается ограничение на ручные счета из меню, и «источник» — это
    #: свойство счёта, а не совпадение строк. У счетов, созданных до появления
    #: поля, значение пустое: это честнее, чем приписать им API.
    source: Mapped[str | None] = mapped_column(String(16))

    expires_at: Mapped[datetime] = mapped_column(UtcDateTime, nullable=False)
    paid_at: Mapped[datetime | None] = mapped_column(UtcDateTime)

    transactions: Mapped[list[Transaction]] = relationship(back_populates="invoice")

    __table_args__ = (
        # Механизм атрибуции: пока инвойс активен, его сумма занята на этом кошельке.
        # Частичный индекс поддержан и PostgreSQL, и SQLite.
        Index(
            "uq_invoice_active_amount",
            "wallet_id",
            "amount_raw",
            unique=True,
            postgresql_where=sa.text(f"status IN {ACTIVE_INVOICE_STATUSES}"),
            sqlite_where=sa.text("status IN ('pending','partial','confirming')"),
        ),
        # Идемпотентность создания: повторный запрос с тем же ключом не создаёт второй инвойс.
        Index(
            "uq_invoice_idempotency",
            "merchant_id",
            "idempotency_key",
            unique=True,
            postgresql_where=sa.text("idempotency_key IS NOT NULL"),
            sqlite_where=sa.text("idempotency_key IS NOT NULL"),
        ),
    )


class Transaction(Base):
    """Обнаруженный перевод токена. Один лог = одна строка."""

    __tablename__ = "transactions"

    id: Mapped[int] = mapped_column(_pk_type(), primary_key=True, autoincrement=True)
    invoice_id: Mapped[int | None] = mapped_column(
        ForeignKey("invoices.id", ondelete="SET NULL"), index=True
    )
    wallet_id: Mapped[int] = mapped_column(
        ForeignKey("wallets.id", ondelete="RESTRICT"), index=True, nullable=False
    )

    network: Mapped[str] = mapped_column(String(32), nullable=False)
    tx_hash: Mapped[str] = mapped_column(String(128), nullable=False)
    log_index: Mapped[int] = mapped_column(Integer, nullable=False)
    block_number: Mapped[int] = mapped_column(BigInteger, nullable=False, index=True)
    block_hash: Mapped[str | None] = mapped_column(String(128))

    from_address: Mapped[str] = mapped_column(String(128), nullable=False)
    to_address: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    contract: Mapped[str] = mapped_column(String(128), nullable=False)
    amount_raw: Mapped[int] = mapped_column(RawAmount, nullable=False)

    confirmations: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    status: Mapped[TransactionStatus] = mapped_column(
        _enum(TransactionStatus, "transaction_status"),
        default=TransactionStatus.DETECTED,
        nullable=False,
    )
    #: Заполняется, если подтверждённый платёж откатился из-за реорга.
    reorged_at: Mapped[datetime | None] = mapped_column(UtcDateTime)
    detected_at: Mapped[datetime] = mapped_column(
        UtcDateTime, default=utcnow, server_default=sa.func.now(), nullable=False
    )

    invoice: Mapped[Invoice | None] = relationship(back_populates="transactions")

    __table_args__ = (
        sa.UniqueConstraint("tx_hash", "log_index", name="uq_transaction_log"),
    )


class UnmatchedTransfer(Base):
    """Перевод, который не удалось сопоставить с инвойсом.

    Обязательная часть некастодиальной схемы: плательщик может округлить сумму,
    и такой платёж нельзя терять — его нужно привязать вручную.
    """

    __tablename__ = "unmatched_transfers"

    id: Mapped[int] = mapped_column(_pk_type(), primary_key=True, autoincrement=True)
    wallet_id: Mapped[int] = mapped_column(
        ForeignKey("wallets.id", ondelete="CASCADE"), index=True, nullable=False
    )
    network: Mapped[str] = mapped_column(String(32), nullable=False)
    tx_hash: Mapped[str] = mapped_column(String(128), nullable=False)
    log_index: Mapped[int] = mapped_column(Integer, nullable=False)
    block_number: Mapped[int] = mapped_column(BigInteger, nullable=False)
    from_address: Mapped[str] = mapped_column(String(128), nullable=False)
    to_address: Mapped[str] = mapped_column(String(128), nullable=False)
    contract: Mapped[str] = mapped_column(String(128), nullable=False)
    amount_raw: Mapped[int] = mapped_column(RawAmount, nullable=False)
    #: Комментарий к переводу, если сеть его несёт (TON, Solana).
    #:
    #: Хранится ради ручной привязки: плательщик часто пишет номер заказа
    #: прямо в переводе, и если автоматика не сопоставила платёж, мерчант
    #: должен увидеть эту подсказку, а не гадать по сумме. В Tron и EVM
    #: комментария у перевода токена нет, там поле остаётся пустым.
    comment: Mapped[str | None] = mapped_column(String(256))
    resolved_invoice_id: Mapped[int | None] = mapped_column(
        ForeignKey("invoices.id", ondelete="SET NULL")
    )
    resolved_at: Mapped[datetime | None] = mapped_column(UtcDateTime)
    created_at: Mapped[datetime] = mapped_column(
        UtcDateTime, default=utcnow, server_default=sa.func.now(), nullable=False
    )

    __table_args__ = (
        sa.UniqueConstraint("tx_hash", "log_index", name="uq_unmatched_log"),
    )


class InvoiceEvent(Base):
    """Аудит переходов состояния инвойса. Без него невозможно разобрать инцидент."""

    __tablename__ = "invoice_events"

    id: Mapped[int] = mapped_column(_pk_type(), primary_key=True, autoincrement=True)
    invoice_id: Mapped[int] = mapped_column(
        ForeignKey("invoices.id", ondelete="CASCADE"), index=True, nullable=False
    )
    from_status: Mapped[str | None] = mapped_column(String(32))
    to_status: Mapped[str] = mapped_column(String(32), nullable=False)
    reason: Mapped[str | None] = mapped_column(String(255))
    created_at: Mapped[datetime] = mapped_column(
        UtcDateTime, default=utcnow, server_default=sa.func.now(), nullable=False
    )


# --- Вебхуки ----------------------------------------------------------------


class WebhookDelivery(Base):
    """Очередь и журнал доставки вебхуков.

    Работает и как очередь: воркер забирает строки через
    `SELECT ... FOR UPDATE SKIP LOCKED`. Поэтому Redis в стеке не нужен.
    """

    __tablename__ = "webhook_deliveries"

    id: Mapped[int] = mapped_column(_pk_type(), primary_key=True, autoincrement=True)
    merchant_id: Mapped[int] = mapped_column(
        ForeignKey("merchants.id", ondelete="CASCADE"), index=True, nullable=False
    )
    invoice_id: Mapped[int | None] = mapped_column(
        ForeignKey("invoices.id", ondelete="SET NULL"), index=True
    )
    event_type: Mapped[str] = mapped_column(String(64), nullable=False)
    url: Mapped[str] = mapped_column(String(2048), nullable=False)
    payload: Mapped[dict] = mapped_column(sa.JSON, nullable=False)
    #: Подпись, которой закончилась последняя попытка. Хранится для разбора
    #: жалоб «подпись не сходится»: timestamp внутри подписи делает её
    #: одноразовой, поэтому заранее посчитать её нельзя.
    signature: Mapped[str | None] = mapped_column(String(255))

    attempt: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    status: Mapped[DeliveryStatus] = mapped_column(
        _enum(DeliveryStatus, "delivery_status"),
        default=DeliveryStatus.PENDING,
        index=True,
        nullable=False,
    )
    status_code: Mapped[int | None] = mapped_column(Integer)
    response_snippet: Mapped[str | None] = mapped_column(String(1024))
    error: Mapped[str | None] = mapped_column(String(512))

    #: Ключ идемпотентности события. Уникальность обеспечивает индекс, а не
    #: проверка перед вставкой: при гонке двух воркеров проверка не спасает.
    dedup_key: Mapped[str | None] = mapped_column(String(128))

    next_attempt_at: Mapped[datetime] = mapped_column(
        UtcDateTime, default=utcnow, index=True, nullable=False
    )
    delivered_at: Mapped[datetime | None] = mapped_column(UtcDateTime)
    created_at: Mapped[datetime] = mapped_column(
        UtcDateTime, default=utcnow, server_default=sa.func.now(), nullable=False
    )

    __table_args__ = (
        # Воркер выбирает созревшие доставки именно по этой паре. Без составного
        # индекса выборка очереди вырождается в полный скан на каждом проходе.
        Index("ix_webhook_due", "status", "next_attempt_at"),
        # Два одинаковых уведомления о том же событии поставить нельзя.
        Index(
            "uq_webhook_dedup",
            "merchant_id",
            "dedup_key",
            unique=True,
            postgresql_where=sa.text("dedup_key IS NOT NULL"),
            sqlite_where=sa.text("dedup_key IS NOT NULL"),
        ),
    )


class MerchantNotification(Base):
    """Сообщение мерчанту в Telegram.

    Очередь, а не прямой вызов: если Telegram недоступен, уведомление о
    сломанном вебхуке не должно потеряться. Иначе мерчант узнает о проблеме
    только тогда, когда клиент пожалуется на отсутствие доступа, — а это уже
    потерянные деньги и репутация.
    """

    __tablename__ = "merchant_notifications"

    id: Mapped[int] = mapped_column(_pk_type(), primary_key=True, autoincrement=True)
    merchant_id: Mapped[int] = mapped_column(
        ForeignKey("merchants.id", ondelete="CASCADE"), index=True, nullable=False
    )
    kind: Mapped[str] = mapped_column(String(64), nullable=False)
    text: Mapped[str] = mapped_column(Text, nullable=False)

    status: Mapped[NotificationStatus] = mapped_column(
        _enum(NotificationStatus, "notification_status"),
        default=NotificationStatus.PENDING,
        index=True,
        nullable=False,
    )
    attempts: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    #: Аренда: воркер сдвигает поле вперёд, чтобы второй воркер не взял ту же
    #: строку. Если процесс умрёт, аренда истечёт и сообщение вернётся в работу.
    next_attempt_at: Mapped[datetime] = mapped_column(
        UtcDateTime, default=utcnow, nullable=False
    )
    sent_at: Mapped[datetime | None] = mapped_column(UtcDateTime)
    error: Mapped[str | None] = mapped_column(String(512))

    #: Ключ идемпотентности: об одном и том же не сообщаем дважды.
    dedup_key: Mapped[str | None] = mapped_column(String(128))
    created_at: Mapped[datetime] = mapped_column(
        UtcDateTime, default=utcnow, server_default=sa.func.now(), nullable=False
    )

    __table_args__ = (
        Index("ix_notification_due", "status", "next_attempt_at"),
        Index(
            "uq_notification_dedup",
            "merchant_id",
            "dedup_key",
            unique=True,
            postgresql_where=sa.text("dedup_key IS NOT NULL"),
            sqlite_where=sa.text("dedup_key IS NOT NULL"),
        ),
    )


class StarsPayment(Base):
    """Платёж в Telegram Stars, учтённый через бота мерчанта.

    Stars нельзя провести через наш шлюз: `sendInvoice` с `currency=XTR`
    работает только с токеном самого бота, а получать чужие токены нельзя.
    Поэтому Invora здесь — учётный слой: бот мерчанта ловит `successful_payment`
    и присылает его нам SDK-хелпером. Смысл — единый ledger и одна статистика
    по крипте и звёздам, а также учёт возвратов.
    """

    __tablename__ = "stars_payments"

    id: Mapped[int] = mapped_column(_pk_type(), primary_key=True, autoincrement=True)
    merchant_id: Mapped[int] = mapped_column(
        ForeignKey("merchants.id", ondelete="CASCADE"), index=True, nullable=False
    )
    #: Идентификатор от Telegram. Идемпотентность идёт по нему, поэтому
    #: повторная отправка того же платежа не создаёт вторую запись.
    telegram_payment_charge_id: Mapped[str] = mapped_column(String(255), nullable=False)
    provider_payment_charge_id: Mapped[str | None] = mapped_column(String(255))

    #: Количество звёзд. Целое: дробных звёзд не бывает.
    amount: Mapped[int] = mapped_column(Integer, nullable=False)
    currency: Mapped[str] = mapped_column(String(8), default="XTR", nullable=False)
    #: То, что мерчант передал в `sendInvoice` — его собственный идентификатор заказа.
    payload: Mapped[str | None] = mapped_column(String(255))
    #: Заполняется, если `payload` совпал с public_id нашего инвойса.
    #: Это только ссылка для отчётности: складывать звёзды с криптой нельзя.
    invoice_public_id: Mapped[str | None] = mapped_column(String(32))
    telegram_user_id: Mapped[int | None] = mapped_column(BigInteger)

    refunded: Mapped[bool] = mapped_column(default=False, nullable=False)
    refunded_at: Mapped[datetime | None] = mapped_column(UtcDateTime)
    paid_at: Mapped[datetime | None] = mapped_column(UtcDateTime)
    #: Исходное событие Telegram — для разбора спорных случаев.
    raw: Mapped[dict | None] = mapped_column(sa.JSON)
    created_at: Mapped[datetime] = mapped_column(
        UtcDateTime, default=utcnow, server_default=sa.func.now(), nullable=False
    )

    __table_args__ = (
        sa.UniqueConstraint(
            "merchant_id", "telegram_payment_charge_id", name="uq_stars_charge"
        ),
        Index("ix_stars_merchant_paid_at", "merchant_id", "paid_at"),
    )


# --- Баланс нашего сервиса --------------------------------------------------


class LedgerEntry(Base):
    """Движение предоплаченного баланса мерчанта.

    Единственная возможная модель монетизации: процент с оборота взять нельзя,
    потому что мы не касаемся средств (см. docs/ARCHITECTURE.md §1).
    """

    __tablename__ = "ledger_entries"

    id: Mapped[int] = mapped_column(_pk_type(), primary_key=True, autoincrement=True)
    #: Мерчант, которому принадлежит движение. Пусто — это деньги БИЗНЕСА:
    #: оплата пакетов, доход на наших адресах. Складывать их с балансом
    #: мерчанта нельзя, поэтому пустое значение здесь осмысленное, а не забытое.
    merchant_id: Mapped[int | None] = mapped_column(
        ForeignKey("merchants.id", ondelete="CASCADE"), index=True
    )
    kind: Mapped[LedgerKind] = mapped_column(_enum(LedgerKind, "ledger_kind"), nullable=False)
    #: Знак задаётся kind: topup положительный, charge отрицательный.
    amount_minor: Mapped[int] = mapped_column(RawAmount, nullable=False)
    currency: Mapped[str] = mapped_column(String(16), nullable=False)
    #: Знаков после запятой у этой монеты.
    #:
    #: Хранится рядом с суммой, потому что без него сумма нечитаема: у USDT
    #: в Tron шесть знаков, у USDT в BSC — восемнадцать, и «5000000» означает
    #: 5 USDT в одном случае и 0.000000000005 в другом. Складывать такие числа
    #: под одним названием нельзя, а восстановить знаковость задним числом
    #: невозможно: контракт в записи не сохранён.
    decimals: Mapped[int] = mapped_column(Integer, default=0, server_default="0", nullable=False)
    ref_invoice_id: Mapped[int | None] = mapped_column(
        ForeignKey("invoices.id", ondelete="SET NULL")
    )
    #: Ссылка на внешний объект, к которому относится движение.
    #:
    #: Для дохода бизнеса это «хеш транзакции:индекс лога» — то, по чему
    #: зачисление опознаётся повторно. Уникальность держит ИНДЕКС, а не
    #: проверка перед вставкой: две одновременные попытки зачислить один
    #: перевод прошли бы проверку обе и создали две записи, то есть удвоили
    #: доход. Проверка остаётся лишь ради понятного сообщения об отказе.
    external_ref: Mapped[str | None] = mapped_column(String(160))
    description: Mapped[str | None] = mapped_column(String(255))
    created_at: Mapped[datetime] = mapped_column(
        UtcDateTime, default=utcnow, server_default=sa.func.now(), nullable=False
    )

    __table_args__ = (
        Index(
            "uq_ledger_external_ref",
            "external_ref",
            unique=True,
            postgresql_where=sa.text("external_ref IS NOT NULL"),
            sqlite_where=sa.text("external_ref IS NOT NULL"),
        ),
    )


class AuditLog(Base):
    __tablename__ = "audit_log"

    id: Mapped[int] = mapped_column(_pk_type(), primary_key=True, autoincrement=True)
    merchant_id: Mapped[int | None] = mapped_column(
        ForeignKey("merchants.id", ondelete="SET NULL"), index=True
    )
    actor: Mapped[str] = mapped_column(String(64), nullable=False)
    action: Mapped[str] = mapped_column(String(64), nullable=False)
    meta: Mapped[dict | None] = mapped_column(sa.JSON)
    created_at: Mapped[datetime] = mapped_column(
        UtcDateTime, default=utcnow, server_default=sa.func.now(), nullable=False
    )


class WatchedAddress(Base):
    """Адрес, который владелец сервиса решил помнить.

    Зачем это в базе, а не в голове. Адреса живут дольше сессии: адрес приёма
    собственных платежей, кошелёк для газа на комиссии, адрес мерчанта,
    за которым надо присмотреть при разборе. Вставлять длинную строку руками
    каждый раз — значит однажды вставить не ту и потом искать, почему баланс
    не сходится.

    Адрес хранится в двух формах: как его ввёл человек (чтобы показать
    знакомое) и в канонической (чтобы сравнивать и запрашивать). Уникальность
    по паре «сеть + канонический адрес»: один и тот же адрес в двух написаниях
    не должен превращаться в две записи.
    """

    __tablename__ = "watched_addresses"

    id: Mapped[int] = mapped_column(_pk_type(), primary_key=True, autoincrement=True)
    network: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    address: Mapped[str] = mapped_column(String(128), nullable=False)
    address_norm: Mapped[str] = mapped_column(String(128), nullable=False)
    label: Mapped[str] = mapped_column(String(255), nullable=False, default="")
    kind: Mapped[WatchedKind] = mapped_column(
        _enum(WatchedKind, "watched_kind"), default=WatchedKind.OURS, nullable=False
    )
    is_active: Mapped[bool] = mapped_column(default=True, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        UtcDateTime, default=utcnow, server_default=sa.func.now(), nullable=False
    )

    __table_args__ = (
        sa.UniqueConstraint("network", "address_norm", name="uq_watched_address"),
    )


class ChainCursor(Base):
    """Докуда просканирована сеть.

    Без сохранённого курсора рестарт воркера либо теряет блоки (пропущенные
    платежи), либо пересканирует всю историю. Оба варианта неприемлемы.
    Основной ключ — имя сети, поэтому строка ровно одна на сеть.
    """

    __tablename__ = "chain_cursors"

    network: Mapped[str] = mapped_column(String(32), primary_key=True)
    last_scanned_block: Mapped[int] = mapped_column(BigInteger, default=0, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        UtcDateTime,
        default=utcnow,
        onupdate=utcnow,
        server_default=sa.func.now(),
        nullable=False,
    )
