"""Сценарии управления мерчантом: кошельки, ключи, вебхук, статистика.

Вся логика живёт здесь, а не в обработчиках Telegram-бота. Обработчик —
тонкий адаптер: собрал данные, вызвал сценарий, напечатал ответ. Так эти
сценарии тестируются без Telegram и переиспользуются в REST API.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from invora.i18n import t
from invora.chains import UnsupportedAddress, normalize_address
from invora.core.assets import UnknownAsset, get_asset, is_verified
from invora.core.security import IssuedApiKey, SecretBox, generate_webhook_secret
from invora.db.models import (
    ApiKey,
    Invoice,
    InvoiceStatus,
    Merchant,
    MerchantStatus,
    Plan,
    UnmatchedTransfer,
    Wallet,
    WalletMode,
    utcnow,
)
from invora.db.models import Transaction as PaymentTransaction
from invora.services.matching import bind_unmatched_transfer
from invora.services.stars import stars_totals
from invora.webhooks.ssrf import WebhookUrlRejected, validate_webhook_url

logger = logging.getLogger(__name__)

#: Потолок активных ключей: без него список ключей растёт бесконечно,
#: а каждый лишний ключ — ещё одна точка утечки.
MAX_ACTIVE_API_KEYS = 10

#: Потолок активных кошельков на сеть и актив.
MAX_WALLETS_PER_ASSET = 5


class MerchantError(Exception):
    """Действие невозможно, причина понятна пользователю."""


# --- Мерчант ----------------------------------------------------------------


async def get_merchant(
    session: AsyncSession, telegram_id: int
) -> Merchant | None:
    result = await session.execute(
        select(Merchant).where(Merchant.telegram_id == telegram_id)
    )
    return result.scalar_one_or_none()


async def get_or_create_merchant(
    session: AsyncSession,
    telegram_id: int,
    *,
    title: str | None = None,
    owner_ids: list[int] | None = None,
) -> tuple[Merchant, bool]:
    """Найти мерчанта по Telegram ID или завести нового.

    Возвращает (мерчант, создан).

    НОВЫЙ МЕРЧАНТ ЖДЁТ ПРОВЕРКИ. Доступ открывает человек, а не регистрация:
    это защита от криминальных потоков крипты, и она должна стоять на входе,
    а не после первой сотни платежей. Владелец сервиса — исключение, иначе
    он модерировал бы сам себя после каждого развёртывания.

    Статус ставится ЗДЕСЬ, а не значением по умолчанию в модели: умолчание
    действует и на служебные создания (тесты, миграции), а «ожидает проверки»
    относится именно к регистрации живого человека.
    """
    existing = await get_merchant(session, telegram_id)
    if existing is not None:
        if title and existing.title != title:
            existing.title = title
        return existing, False

    # owner_ids=None означает служебный вызов (тесты, миграции, скрипты):
    # там модерация не нужна, и поведение остаётся прежним. Живая
    # регистрация всегда передаёт список владельцев, поэтому проверка
    # включается ровно там, где должна.
    if owner_ids is None:
        status = MerchantStatus.ACTIVE
    elif telegram_id in owner_ids:
        status = MerchantStatus.ACTIVE
    else:
        status = MerchantStatus.PENDING
    merchant = Merchant(
        telegram_id=telegram_id,
        title=title,
        plan=Plan.FREE,
        status=status,
    )
    session.add(merchant)
    await session.flush()
    logger.info(
        "заведён мерчант %s (telegram %s), статус %s",
        merchant.id,
        telegram_id,
        merchant.status.value,
    )
    return merchant, True


# --- Кошельки ---------------------------------------------------------------


async def add_wallet(
    session: AsyncSession,
    merchant: Merchant,
    *,
    network: str,
    asset_symbol: str,
    address: str,
    mode: WalletMode = WalletMode.AMOUNT,
) -> Wallet:
    """Добавить кошелёк мерчанта.

    Адрес нормализуется и проверяется сразу: принять адрес в неизвестном
    формате значит потерять все платежи на него, не заметив этого.
    """
    try:
        asset = get_asset(network, asset_symbol)
    except UnknownAsset as exc:
        raise MerchantError(str(exc)) from exc

    if not is_verified(asset):
        raise MerchantError(t("err.wallet.asset_unverified", asset=asset.key))

    if mode is WalletMode.HD:
        raise MerchantError(t("err.wallet.hd_unsupported"))

    try:
        normalized = normalize_address(asset.network, address)
    except UnsupportedAddress as exc:
        raise MerchantError(t("err.address.rejected", reason=exc)) from exc

    result = await session.execute(
        select(Wallet).where(
            Wallet.merchant_id == merchant.id,
            Wallet.network == asset.network,
            Wallet.asset == asset.symbol,
            Wallet.address_norm == normalized,
        )
    )
    existing = result.scalar_one_or_none()
    if existing is not None:
        if not existing.is_active:
            existing.is_active = True
            await session.flush()
            return existing
        raise MerchantError(t("err.wallet.exists"))

    active_count = await session.scalar(
        select(func.count(Wallet.id)).where(
            Wallet.merchant_id == merchant.id,
            Wallet.network == asset.network,
            Wallet.asset == asset.symbol,
            Wallet.is_active.is_(True),
        )
    )
    if (active_count or 0) >= MAX_WALLETS_PER_ASSET:
        raise MerchantError(
                    t("err.wallet.limit", asset=asset.key, limit=MAX_WALLETS_PER_ASSET)
                )

    wallet = Wallet(
        merchant_id=merchant.id,
        network=asset.network,
        asset=asset.symbol,
        address=address.strip(),
        address_norm=normalized,
        mode=mode,
    )
    session.add(wallet)
    await session.flush()
    logger.info("мерчант %s добавил кошелёк %s (%s)", merchant.id, wallet.id, asset.key)
    return wallet


async def list_wallets(
    session: AsyncSession, merchant: Merchant, *, active_only: bool = True
) -> list[Wallet]:
    statement = select(Wallet).where(Wallet.merchant_id == merchant.id)
    if active_only:
        statement = statement.where(Wallet.is_active.is_(True))
    statement = statement.order_by(Wallet.id)
    return list((await session.execute(statement)).scalars().all())


async def get_wallet(
    session: AsyncSession, merchant: Merchant, wallet_id: int
) -> Wallet:
    wallet = await session.get(Wallet, wallet_id)
    if wallet is None or wallet.merchant_id != merchant.id:
        raise MerchantError(t("err.wallet.not_found"))
    return wallet


async def set_wallet_active(
    session: AsyncSession, merchant: Merchant, wallet_id: int, *, active: bool
) -> Wallet:
    wallet = await get_wallet(session, merchant, wallet_id)
    if not active:
        # Отключать кошелёк с активными инвойсами нельзя: платежи по ним
        # всё ещё могут прийти, и их некому будет сопоставить.
        active_invoices = await session.scalar(
            select(func.count(Invoice.id)).where(
                Invoice.wallet_id == wallet.id,
                Invoice.status.in_(
                    (
                        InvoiceStatus.PENDING.value,
                        InvoiceStatus.PARTIAL.value,
                        InvoiceStatus.CONFIRMING.value,
                    )
                ),
            )
        )
        if active_invoices:
            raise MerchantError(
                        t("err.wallet.invoices_open", count=active_invoices)
                    )
    wallet.is_active = active
    await session.flush()
    return wallet


# --- API-ключи --------------------------------------------------------------


async def issue_api_key(
    session: AsyncSession,
    merchant: Merchant,
    *,
    env: str = "live",
    label: str | None = None,
) -> IssuedApiKey:
    """Выпустить ключ. Полное значение возвращается один раз и не хранится."""
    active = await session.scalar(
        select(func.count(ApiKey.id)).where(
            ApiKey.merchant_id == merchant.id, ApiKey.revoked_at.is_(None)
        )
    )
    if (active or 0) >= MAX_ACTIVE_API_KEYS:
        raise MerchantError(t("err.key.limit", limit=MAX_ACTIVE_API_KEYS))

    issued = IssuedApiKey.generate(env=env)
    session.add(
        ApiKey(
            merchant_id=merchant.id,
            prefix=issued.prefix,
            key_hash=issued.key_hash,
            label=label,
        )
    )
    await session.flush()
    logger.info("мерчант %s выпустил API-ключ %s", merchant.id, issued.prefix)
    return issued


async def list_api_keys(session: AsyncSession, merchant: Merchant) -> list[ApiKey]:
    statement = (
        select(ApiKey)
        .where(ApiKey.merchant_id == merchant.id)
        .order_by(ApiKey.id.desc())
    )
    return list((await session.execute(statement)).scalars().all())


async def revoke_api_key(
    session: AsyncSession, merchant: Merchant, key_id: int
) -> ApiKey:
    key = await session.get(ApiKey, key_id)
    if key is None or key.merchant_id != merchant.id:
        raise MerchantError(t("err.key.not_found"))
    if key.revoked_at is not None:
        raise MerchantError(t("err.key.revoked"))
    key.revoked_at = utcnow()
    await session.flush()
    logger.info("мерчант %s отозвал ключ %s", merchant.id, key.prefix)
    return key


# --- Вебхук -----------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class WebhookSetup:
    url: str
    #: Секрет показывается один раз — при установке или ротации.
    secret: str | None = None
    rotated: bool = False


def allow_local_targets() -> bool:
    """Разрешены ли локальные цели вебхука.

    Только для режима разработки: без этого репетицию нельзя провести
    с приёмником на `127.0.0.1`. В проде запрещено — проверяет preflight.
    """
    from invora.core.config import get_settings

    return get_settings().webhook_allow_local_targets


async def set_webhook(
    session: AsyncSession,
    merchant: Merchant,
    *,
    url: str | None,
    secret_box: SecretBox,
    resolver=None,
) -> WebhookSetup | None:
    """Задать или убрать URL вебхука.

    URL проверяется сразу на SSRF. Лучше отказать здесь с понятной причиной,
    чем молча не доставлять события потом: молчание выглядит как «платежей нет».
    """
    if url is None or not url.strip():
        merchant.webhook_url = None
        await session.flush()
        return None

    candidate = url.strip()
    try:
        await validate_webhook_url(
            candidate, resolver=resolver, allow_local=allow_local_targets()
        )
    except WebhookUrlRejected as exc:
        raise MerchantError(t("err.hook.rejected", reason=exc)) from exc

    rotated = False
    secret: str | None = None
    if not merchant.webhook_secret_enc:
        secret = generate_webhook_secret()
        merchant.webhook_secret_enc = secret_box.encrypt(secret)

    merchant.webhook_url = candidate
    await session.flush()
    return WebhookSetup(url=candidate, secret=secret, rotated=rotated)


async def rotate_webhook_secret(
    session: AsyncSession, merchant: Merchant, *, secret_box: SecretBox
) -> str:
    """Сменить webhook-секрет.

    Старый секрет перестаёт работать немедленно: если он утёк, ждать нельзя.
    """
    secret = generate_webhook_secret()
    merchant.webhook_secret_enc = secret_box.encrypt(secret)
    await session.flush()
    logger.info("мерчант %s сменил webhook-секрет", merchant.id)
    return secret


async def get_webhook_secret(
    merchant: Merchant, *, secret_box: SecretBox
) -> str | None:
    """Показать действующий секрет владельцу.

    Это не противоречие безопасности: секрет нужен мерчанту для проверки
    подписи, а доступ к боту уже подтверждён Telegram ID. В БД он лежит
    зашифрованным и в API не отдаётся.
    """
    if not merchant.webhook_secret_enc:
        return None
    return secret_box.decrypt(merchant.webhook_secret_enc)


# --- Статистика -------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class VolumeLine:
    network: str
    asset: str
    decimals: int
    invoices: int
    received_raw: int


@dataclass(frozen=True, slots=True)
class MerchantStats:
    invoices_total: int
    by_status: dict[str, int]
    paid_last_7_days: int
    wallets_active: int
    api_keys_active: int
    unmatched_open: int
    webhook_configured: bool
    volumes: list[VolumeLine] = field(default_factory=list)
    #: Звёзды учтены отдельно от крипты: у них нет ни адреса, ни десятичных,
    #: и складывать их с суммами активов нельзя.
    stars_payments: int = 0
    stars_net: int = 0
    stars_refunded: int = 0


async def merchant_stats(
    session: AsyncSession, merchant: Merchant, *, now: datetime | None = None
) -> MerchantStats:
    current = now or utcnow()

    status_rows = (
        await session.execute(
            select(Invoice.status, func.count(Invoice.id))
            .where(Invoice.merchant_id == merchant.id)
            .group_by(Invoice.status)
        )
    ).all()
    by_status = {status.value: 0 for status in InvoiceStatus}
    for status, count in status_rows:
        key = status.value if hasattr(status, "value") else str(status)
        by_status[key] = count

    paid_last_7_days = await session.scalar(
        select(func.count(Invoice.id)).where(
            Invoice.merchant_id == merchant.id,
            Invoice.status == InvoiceStatus.PAID,
            Invoice.paid_at.is_not(None),
            Invoice.paid_at >= current - timedelta(days=7),
        )
    )

    # Суммы считаются в Python, а не через `SUM` в SQL: на SQLite денежные
    # величины хранятся строками, и SQL-сумма перевела бы их в REAL, потеряв
    # точность на 18-значных активах. Объёмы здесь небольшие, так что это
    # ещё и дешевле, чем риск молчаливой потери копеек.
    paid_rows = (
        await session.execute(
            select(
                Invoice.network,
                Invoice.asset,
                Invoice.decimals,
                Invoice.received_raw,
            ).where(
                Invoice.merchant_id == merchant.id,
                Invoice.status == InvoiceStatus.PAID,
            )
        )
    ).all()

    buckets: dict[tuple[str, str, int], list[int]] = {}
    for network, asset, decimals, received in paid_rows:
        bucket = buckets.setdefault((network, asset, decimals), [0, 0])
        bucket[0] += 1
        bucket[1] += int(received or 0)

    wallets_active = await session.scalar(
        select(func.count(Wallet.id)).where(
            Wallet.merchant_id == merchant.id, Wallet.is_active.is_(True)
        )
    )
    api_keys_active = await session.scalar(
        select(func.count(ApiKey.id)).where(
            ApiKey.merchant_id == merchant.id, ApiKey.revoked_at.is_(None)
        )
    )
    unmatched_open = await session.scalar(
        select(func.count(UnmatchedTransfer.id))
        .join(Wallet, Wallet.id == UnmatchedTransfer.wallet_id)
        .where(Wallet.merchant_id == merchant.id, UnmatchedTransfer.resolved_at.is_(None))
    )

    stars = await stars_totals(session, merchant)

    return MerchantStats(
        invoices_total=sum(by_status.values()),
        by_status=by_status,
        paid_last_7_days=paid_last_7_days or 0,
        wallets_active=wallets_active or 0,
        api_keys_active=api_keys_active or 0,
        unmatched_open=unmatched_open or 0,
        webhook_configured=bool(merchant.webhook_url),
        stars_payments=stars["payments"],
        stars_net=stars["net_stars"],
        stars_refunded=stars["refunded_stars"],
        volumes=[
            VolumeLine(
                network=network,
                asset=asset,
                decimals=decimals,
                invoices=count,
                received_raw=total,
            )
            for (network, asset, decimals), (count, total) in sorted(buckets.items())
        ],
    )


# --- Несопоставленные платежи -----------------------------------------------


async def list_unmatched(
    session: AsyncSession, merchant: Merchant, *, limit: int = 10, include_resolved: bool = False
) -> list[UnmatchedTransfer]:
    statement = (
        select(UnmatchedTransfer)
        .join(Wallet, Wallet.id == UnmatchedTransfer.wallet_id)
        .where(Wallet.merchant_id == merchant.id)
        .order_by(UnmatchedTransfer.id.desc())
        .limit(limit)
    )
    if not include_resolved:
        statement = statement.where(UnmatchedTransfer.resolved_at.is_(None))
    return list((await session.execute(statement)).scalars().all())


async def get_unmatched(
    session: AsyncSession, merchant: Merchant, unmatched_id: int
) -> UnmatchedTransfer:
    result = await session.execute(
        select(UnmatchedTransfer)
        .join(Wallet, Wallet.id == UnmatchedTransfer.wallet_id)
        .where(
            UnmatchedTransfer.id == unmatched_id,
            Wallet.merchant_id == merchant.id,
        )
    )
    transfer = result.scalar_one_or_none()
    if transfer is None:
        raise MerchantError(t("err.transfer.not_found"))
    return transfer


async def bind_unmatched(
    session: AsyncSession,
    merchant: Merchant,
    *,
    unmatched_id: int,
    invoice_public_id: str,
) -> tuple[UnmatchedTransfer, Invoice, str]:
    """Привязать несопоставленный перевод к инвойсу.

    Возвращает (перевод, инвойс, категория платежа).
    """
    transfer = await get_unmatched(session, merchant, unmatched_id)
    if transfer.resolved_at is not None:
        raise MerchantError(t("err.transfer.bound"))

    invoice = await session.scalar(
        select(Invoice).where(
            Invoice.public_id == invoice_public_id.strip(),
            Invoice.merchant_id == merchant.id,
        )
    )
    if invoice is None:
        raise MerchantError(
                    t("err.invoice.not_found_for_merchant", number=invoice_public_id)
                )

    if invoice.network != transfer.network or invoice.contract != transfer.contract:
        raise MerchantError(
                    t(
                        "err.transfer.network_mismatch",
                        transfer=transfer.network,
                        invoice=invoice.network,
                    )
                )

    wallet = await session.get(Wallet, transfer.wallet_id)
    if wallet is None or wallet.merchant_id != merchant.id:
        raise MerchantError(t("err.transfer.wallet_missing"))

    try:
        kind = await bind_unmatched_transfer(
            session, wallet=wallet, unmatched=transfer, invoice=invoice
        )
    except ValueError as exc:
        raise MerchantError(str(exc)) from exc

    logger.info(
        "мерчант %s привязал перевод %s к инвойсу %s (%s)",
        merchant.id,
        transfer.id,
        invoice.public_id,
        kind,
    )
    return transfer, invoice, kind


async def find_invoice_by_public_id(
    session: AsyncSession, merchant: Merchant, public_id: str
) -> Invoice | None:
    return await session.scalar(
        select(Invoice).where(
            Invoice.public_id == public_id.strip(),
            Invoice.merchant_id == merchant.id,
        )
    )


async def recent_payments(
    session: AsyncSession, merchant: Merchant, *, limit: int = 10, offset: int = 0
) -> list[tuple[Invoice, PaymentTransaction]]:
    """Последние переводы: (инвойс, перевод).

    Возвращается перевод целиком, а не только сумма с хешем: состояние перевода
    здесь так же важно, как сумма. «Пришёл, но подтверждается» и «подтверждён»
    — это разные ответы покупателю, и по одному лишь факту записи их не
    различить. Отдельно показывается и откат: платёж, исчезнувший из цепи,
    обязан быть виден, иначе о нём узнают только из реорга.
    """
    rows = await session.execute(
        select(Invoice, PaymentTransaction)
        .join(PaymentTransaction, PaymentTransaction.invoice_id == Invoice.id)
        .where(Invoice.merchant_id == merchant.id)
        .order_by(PaymentTransaction.id.desc())
        .limit(limit)
        .offset(max(0, offset))
    )
    return [(invoice, transfer) for invoice, transfer in rows.all()]


async def payments_count(session: AsyncSession, merchant: Merchant) -> int:
    """Сколько всего зачислений — для постраничного показа.

    Без общего числа нельзя понять, есть ли следующая страница, и кнопка
    «дальше» либо ведёт в пустоту, либо её нет там, где она нужна.
    """
    total = await session.scalar(
        select(func.count(PaymentTransaction.id))
        .join(Invoice, Invoice.id == PaymentTransaction.invoice_id)
        .where(Invoice.merchant_id == merchant.id)
    )
    return int(total or 0)


@dataclass(frozen=True, slots=True)
class InvoiceCard:
    """Инвойс со всем, что нужно, чтобы ответить на вопрос «что с ним?»."""

    invoice: Invoice
    wallet: Wallet | None
    transactions: list[PaymentTransaction]

    @property
    def confirmations(self) -> int:
        """Сколько подтверждений набрал самый подтверждённый перевод."""
        return max((item.confirmations or 0 for item in self.transactions), default=0)


async def invoice_card(
    session: AsyncSession, merchant: Merchant, *, invoice_id: int
) -> InvoiceCard:
    """Инвойс по внутреннему номеру — только если он принадлежит мерчанту.

    Фильтр по мерчанту здесь не украшение: без него чужой инвойс открывался бы
    по угаданному номеру, а вместе с ним — адрес кошелька и суммы другого
    человека.
    """
    invoice = await session.scalar(
        select(Invoice).where(
            Invoice.id == invoice_id, Invoice.merchant_id == merchant.id
        )
    )
    if invoice is None:
        raise MerchantError(t("err.invoice.not_found"))
    return await _card_of(session, invoice)


async def invoice_card_by_public_id(
    session: AsyncSession, merchant: Merchant, public_id: str
) -> InvoiceCard:
    """Инвойс по номеру, который видит покупатель.

    Ради этого поиск и нужен: покупатель присылает номер из чека или из
    переписки, и мерчант должен увидеть, что с этим счётом, а не искать
    его в выгрузке.
    """
    invoice = await find_invoice_by_public_id(session, merchant, public_id)
    if invoice is None:
        raise MerchantError(t("err.invoice.not_found_by_number"))
    return await _card_of(session, invoice)


async def _card_of(session: AsyncSession, invoice: Invoice) -> InvoiceCard:
    wallet = await session.get(Wallet, invoice.wallet_id)
    transactions = list(
        (
            await session.execute(
                select(PaymentTransaction)
                .where(PaymentTransaction.invoice_id == invoice.id)
                .order_by(PaymentTransaction.id.desc())
            )
        )
        .scalars()
        .all()
    )
    return InvoiceCard(invoice=invoice, wallet=wallet, transactions=transactions)
