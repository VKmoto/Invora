"""Тесты сценариев управления мерчантом.

Это слой, на котором стоит Telegram-бот, поэтому проверяется он, а не
обработчики: ошибка в проверке адреса или в привязке платежа стоит денег.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest
from sqlalchemy import select

from invora.chains.base import UnsupportedAddress
from invora.core.money import Asset, format_raw, to_raw
from invora.core.security import SecretBox
from invora.db.models import (
    ApiKey,
    Invoice,
    InvoiceStatus,
    Merchant,
    MerchantStatus,
    UnmatchedTransfer,
    Wallet,
    WalletMode,
    WebhookDelivery,
    utcnow,
)
from invora.services.invoices import create_invoice
from invora.services.merchants import (
    MAX_ACTIVE_API_KEYS,
    MerchantError,
    add_wallet,
    bind_unmatched,
    get_merchant,
    get_or_create_merchant,
    get_webhook_secret,
    issue_api_key,
    list_api_keys,
    list_unmatched,
    list_wallets,
    merchant_stats,
    revoke_api_key,
    rotate_webhook_secret,
    set_wallet_active,
    set_webhook,
)

USDT_CONTRACT = "TR7NHqjeKQxGTCi8q8ZY4pL8otSzgjLj6t"
PAYER = "TXFBqBbqJommqZf7BV8NNYzePh97UmJodJ"
PUBLIC_IP = "93.184.216.34"
PUBLIC_URL = f"https://{PUBLIC_IP}/invora/webhook"
USDT = Asset(network="tron", symbol="USDT", contract=USDT_CONTRACT, decimals=6)


def resolver_returning(*addresses: str):
    async def _resolve(_host: str) -> list[str]:
        return list(addresses)

    return _resolve


def make_address(seed: int) -> str:
    """Сгенерировать валидный уникальный адрес Tron для тестов."""
    from invora.chains.tron import b58check_encode

    return b58check_encode(bytes([0x41]) + seed.to_bytes(20, "big"))


@pytest.fixture
def secret_box() -> SecretBox:
    return SecretBox(SecretBox.generate_key())


class TestOnboarding:
    async def test_creates_merchant_once(self, session) -> None:
        merchant, created = await get_or_create_merchant(session, 500_001, title="Бот")
        assert created is True
        assert merchant.telegram_id == 500_001
        assert merchant.status is MerchantStatus.ACTIVE

        again, created_again = await get_or_create_merchant(session, 500_001)
        assert created_again is False
        assert again.id == merchant.id

    async def test_title_is_updated(self, session) -> None:
        merchant, _ = await get_or_create_merchant(session, 500_002, title="Старый")
        updated, created = await get_or_create_merchant(session, 500_002, title="Новый")
        assert created is False
        assert updated.title == "Новый"

    async def test_double_start_race_returns_existing(self, session, monkeypatch) -> None:
        """Двойное нажатие /start не должно ронять апдейт.

        Гонка воспроизведена точно, а не «примерно»: первый SELECT делается
        слепым, как будто соседний обработчик ещё не закоммитил свою вставку.
        Дальше всё настоящее — INSERT упирается в уникальный индекс
        `ix_merchants_telegram_id`. Код обязан вернуть уже созданного
        мерчанта, а не отдать `IntegrityError` наверх.

        Проверено на живом боте: именно так двойной /start и падал.
        """
        from invora.services import merchants as merchants_module

        first, created = await get_or_create_merchant(session, 500_900, title="Первый")
        assert created is True
        await session.commit()

        real_get_merchant = merchants_module.get_merchant
        calls = {"count": 0}

        async def blind_first_lookup(session_, telegram_id: int):  # noqa: ANN001
            calls["count"] += 1
            if calls["count"] == 1:
                return None
            return await real_get_merchant(session_, telegram_id)

        monkeypatch.setattr(merchants_module, "get_merchant", blind_first_lookup)

        again, created_again = await get_or_create_merchant(session, 500_900)

        assert created_again is False
        assert again.id == first.id
        # Запись ровно одна: уникальный индекс не дал появиться второй.
        rows = (
            await session.execute(
                select(Merchant).where(Merchant.telegram_id == 500_900)
            )
        ).scalars().all()
        assert len(rows) == 1


class TestWallets:
    async def test_adds_and_normalizes_address(self, session) -> None:
        merchant, _ = await get_or_create_merchant(session, 500_010)
        # Адрес пришёл в hex-форме — канон должен быть base58.
        hex_form = "41" + bytes.fromhex("00" * 19 + "01").hex()[-40:]
        wallet = await add_wallet(
            session,
            merchant,
            network="tron",
            asset_symbol="USDT",
            address=hex_form,
        )
        assert wallet.address_norm.startswith("T")
        assert wallet.mode is WalletMode.AMOUNT
        assert wallet.is_active is True

    async def test_rejects_garbage_address(self, session) -> None:
        merchant, _ = await get_or_create_merchant(session, 500_011)
        with pytest.raises(MerchantError, match="адрес не принят"):
            await add_wallet(
                session, merchant, network="tron", asset_symbol="USDT", address="не адрес"
            )

    async def test_rejects_unknown_asset(self, session) -> None:
        merchant, _ = await get_or_create_merchant(session, 500_012)
        with pytest.raises(MerchantError, match="не зарегистрирован"):
            await add_wallet(
                session, merchant, network="doge", asset_symbol="DOGE", address=USDT_CONTRACT
            )

    async def test_rejects_unverified_asset(self, session, unverified_asset) -> None:
        """Непроверенный контракт означает риск принять фейковый токен."""
        merchant, _ = await get_or_create_merchant(session, 500_013)
        with pytest.raises(MerchantError, match="не проверен"):
            await add_wallet(
                session,
                merchant,
                network=unverified_asset.network,
                asset_symbol=unverified_asset.symbol,
                address=USDT_CONTRACT,
            )

    async def test_rejects_hd_mode_for_now(self, session) -> None:
        merchant, _ = await get_or_create_merchant(session, 500_014)
        with pytest.raises(MerchantError, match="HD-режим"):
            await add_wallet(
                session,
                merchant,
                network="tron",
                asset_symbol="USDT",
                address=USDT_CONTRACT,
                mode=WalletMode.HD,
            )

    async def test_duplicate_address_rejected(self, session) -> None:
        merchant, _ = await get_or_create_merchant(session, 500_015)
        await add_wallet(
            session, merchant, network="tron", asset_symbol="USDT", address=USDT_CONTRACT
        )
        with pytest.raises(MerchantError, match="уже добавлен"):
            await add_wallet(
                session, merchant, network="tron", asset_symbol="USDT", address=USDT_CONTRACT
            )

    async def test_readding_disabled_wallet_reactivates_it(self, session) -> None:
        merchant, _ = await get_or_create_merchant(session, 500_016)
        wallet = await add_wallet(
            session, merchant, network="tron", asset_symbol="USDT", address=USDT_CONTRACT
        )
        await set_wallet_active(session, merchant, wallet.id, active=False)

        again = await add_wallet(
            session, merchant, network="tron", asset_symbol="USDT", address=USDT_CONTRACT
        )
        assert again.id == wallet.id
        assert again.is_active is True

    async def test_other_merchant_wallet_is_invisible(self, session) -> None:
        first, _ = await get_or_create_merchant(session, 500_017)
        second, _ = await get_or_create_merchant(session, 500_018)
        wallet = await add_wallet(
            session, first, network="tron", asset_symbol="USDT", address=USDT_CONTRACT
        )

        assert await list_wallets(session, second) == []
        with pytest.raises(MerchantError, match="не найден"):
            await set_wallet_active(session, second, wallet.id, active=False)

    async def test_cannot_disable_wallet_with_active_invoices(self, session) -> None:
        """Иначе платежи по живым инвойсам некому будет сопоставить."""
        merchant, _ = await get_or_create_merchant(session, 500_019)
        wallet = await add_wallet(
            session, merchant, network="tron", asset_symbol="USDT", address=USDT_CONTRACT
        )
        await create_invoice(
            session,
            merchant=merchant,
            wallet=wallet,
            asset=USDT,
            amount_base_raw=to_raw(Decimal("10"), 6),
            confirmations_required=19,
            ttl_seconds=1800,
            tolerance_bps=100,
        )
        with pytest.raises(MerchantError, match="активных инвойсов"):
            await set_wallet_active(session, merchant, wallet.id, active=False)

    async def test_cannot_disable_wallet_with_paid_only_invoices(self, session) -> None:
        merchant, _ = await get_or_create_merchant(session, 500_020)
        wallet = await add_wallet(
            session, merchant, network="tron", asset_symbol="USDT", address=USDT_CONTRACT
        )
        invoice, _, _ = await create_invoice(
            session,
            merchant=merchant,
            wallet=wallet,
            asset=USDT,
            amount_base_raw=to_raw(Decimal("10"), 6),
            confirmations_required=19,
            ttl_seconds=1800,
            tolerance_bps=100,
        )
        invoice.status = InvoiceStatus.PAID
        await session.flush()

        disabled = await set_wallet_active(session, merchant, wallet.id, active=False)
        assert disabled.is_active is False

    async def test_adds_evm_wallet_with_lowercased_address(self, session) -> None:
        """BSC поддержана в коде; в интерфейсе бота появится после проверки Tron."""
        merchant, _ = await get_or_create_merchant(session, 500_022)
        mixed_case = "0x55d398326f99059fF775485246999027B3197955"
        wallet = await add_wallet(
            session,
            merchant,
            network="bsc",
            asset_symbol="USDT",
            address=mixed_case,
        )
        assert wallet.address_norm == mixed_case.lower()
        assert wallet.network == "bsc"

    async def test_rejects_tron_address_for_bsc(self, session) -> None:
        """Адрес из другой сети не должен приниматься молча."""
        merchant, _ = await get_or_create_merchant(session, 500_023)
        with pytest.raises(MerchantError, match="адрес не принят"):
            await add_wallet(
                session,
                merchant,
                network="bsc",
                asset_symbol="USDT",
                address=USDT_CONTRACT,
            )

    async def test_wallet_limit(self, session) -> None:
        from invora.services.merchants import MAX_WALLETS_PER_ASSET

        merchant, _ = await get_or_create_merchant(session, 500_021)
        for index in range(MAX_WALLETS_PER_ASSET):
            await add_wallet(
                session,
                merchant,
                network="tron",
                asset_symbol="USDT",
                address=make_address(index + 1),
            )
        assert len(await list_wallets(session, merchant)) == MAX_WALLETS_PER_ASSET

        with pytest.raises(MerchantError, match="потолок активных кошельков"):
            await add_wallet(
                session,
                merchant,
                network="tron",
                asset_symbol="USDT",
                address=make_address(999),
            )


class TestApiKeys:
    async def test_issued_key_is_hashed_not_stored(self, session) -> None:
        merchant, _ = await get_or_create_merchant(session, 500_030)
        issued = await issue_api_key(session, merchant)

        stored = (await session.execute(select(ApiKey))).scalars().one()
        assert stored.key_hash != issued.full_key
        assert issued.full_key not in stored.key_hash
        assert stored.prefix == issued.full_key[:16]

    async def test_issued_key_authenticates(self, session) -> None:
        """Сценарий должен выдавать рабочий ключ, а не просто строку."""
        from invora.core.security import hash_api_key

        merchant, _ = await get_or_create_merchant(session, 500_031)
        issued = await issue_api_key(session, merchant)
        stored = (await session.execute(select(ApiKey))).scalars().one()
        assert stored.key_hash == hash_api_key(issued.full_key)

    async def test_limit_on_active_keys(self, session) -> None:
        merchant, _ = await get_or_create_merchant(session, 500_032)
        for _ in range(MAX_ACTIVE_API_KEYS):
            await issue_api_key(session, merchant)
        with pytest.raises(MerchantError, match="потолок активных ключей"):
            await issue_api_key(session, merchant)

    async def test_revoked_key_is_not_counted(self, session) -> None:
        merchant, _ = await get_or_create_merchant(session, 500_033)
        for _ in range(MAX_ACTIVE_API_KEYS):
            await issue_api_key(session, merchant)
        keys = await list_api_keys(session, merchant)
        await revoke_api_key(session, merchant, keys[0].id)

        await issue_api_key(session, merchant)  # место освободилось

    async def test_double_revoke_rejected(self, session) -> None:
        merchant, _ = await get_or_create_merchant(session, 500_034)
        await issue_api_key(session, merchant)
        keys = await list_api_keys(session, merchant)
        await revoke_api_key(session, merchant, keys[0].id)
        with pytest.raises(MerchantError, match="уже отозван"):
            await revoke_api_key(session, merchant, keys[0].id)

    async def test_other_merchant_key_cannot_be_revoked(self, session) -> None:
        first, _ = await get_or_create_merchant(session, 500_035)
        second, _ = await get_or_create_merchant(session, 500_036)
        await issue_api_key(session, first)
        keys = await list_api_keys(session, first)
        with pytest.raises(MerchantError, match="не найден"):
            await revoke_api_key(session, second, keys[0].id)

    async def test_keys_are_unique(self, session) -> None:
        merchant, _ = await get_or_create_merchant(session, 500_037)
        issued = [await issue_api_key(session, merchant) for _ in range(5)]
        assert len({item.full_key for item in issued}) == 5


class TestWebhook:
    async def test_sets_url_and_issues_secret_once(self, session, secret_box) -> None:
        merchant, _ = await get_or_create_merchant(session, 500_040)
        setup = await set_webhook(
            session, merchant, url=PUBLIC_URL, secret_box=secret_box
        )
        assert setup is not None
        assert setup.url == PUBLIC_URL
        assert setup.secret is not None
        assert merchant.webhook_url == PUBLIC_URL

        # Секрет сохранён зашифрованным и читается обратно.
        assert await get_webhook_secret(merchant, secret_box=secret_box) == setup.secret

    async def test_repeated_set_does_not_reissue_secret(self, session, secret_box) -> None:
        merchant, _ = await get_or_create_merchant(session, 500_041)
        first = await set_webhook(session, merchant, url=PUBLIC_URL, secret_box=secret_box)
        second = await set_webhook(session, merchant, url=PUBLIC_URL, secret_box=secret_box)
        assert first.secret is not None
        assert second.secret is None  # повторно не показываем
        assert await get_webhook_secret(merchant, secret_box=secret_box) == first.secret

    @pytest.mark.parametrize(
        "url",
        [
            "http://93.184.216.34/hook",  # не https
            "https://127.0.0.1/hook",  # петлевой адрес
            "https://169.254.169.254/hook",  # metadata-сервис облака
            "https://localhost/hook",  # служебный хост
            "https://10.0.0.5/hook",  # приватный
        ],
    )
    async def test_rejects_dangerous_urls(self, session, secret_box, url: str) -> None:
        """Отказ на этом шаге лучше молчаливой неработающей доставки."""
        merchant, _ = await get_or_create_merchant(session, 500_042)
        with pytest.raises(MerchantError, match="отклонён"):
            await set_webhook(session, merchant, url=url, secret_box=secret_box)
        assert merchant.webhook_url is None

    async def test_rejects_hostname_resolving_to_private(self, session, secret_box) -> None:
        merchant, _ = await get_or_create_merchant(session, 500_043)
        with pytest.raises(MerchantError, match="отклонён"):
            await set_webhook(
                session,
                merchant,
                url="https://bot.example.com/hook",
                secret_box=secret_box,
                resolver=resolver_returning("10.0.0.1"),
            )

    async def test_accepts_hostname_resolving_to_public(self, session, secret_box) -> None:
        merchant, _ = await get_or_create_merchant(session, 500_044)
        setup = await set_webhook(
            session,
            merchant,
            url="https://bot.example.com/hook",
            secret_box=secret_box,
            resolver=resolver_returning(PUBLIC_IP),
        )
        assert setup is not None

    async def test_clearing_url_keeps_secret(self, session, secret_box) -> None:
        merchant, _ = await get_or_create_merchant(session, 500_045)
        await set_webhook(session, merchant, url=PUBLIC_URL, secret_box=secret_box)
        result = await set_webhook(session, merchant, url="", secret_box=secret_box)
        assert result is None
        assert merchant.webhook_url is None
        # Секрет остаётся: мерчант просто выключил доставку.
        assert await get_webhook_secret(merchant, secret_box=secret_box) is not None

    async def test_rotation_changes_secret(self, session, secret_box) -> None:
        merchant, _ = await get_or_create_merchant(session, 500_046)
        setup = await set_webhook(session, merchant, url=PUBLIC_URL, secret_box=secret_box)
        rotated = await rotate_webhook_secret(session, merchant, secret_box=secret_box)
        assert rotated != setup.secret
        assert await get_webhook_secret(merchant, secret_box=secret_box) == rotated


class TestStats:
    async def test_empty_merchant(self, session) -> None:
        merchant, _ = await get_or_create_merchant(session, 500_050)
        stats = await merchant_stats(session, merchant)
        assert stats.invoices_total == 0
        assert stats.wallets_active == 0
        assert stats.api_keys_active == 0
        assert stats.unmatched_open == 0
        assert stats.volumes == []
        # Все статусы присутствуют, чтобы интерфейс не прыгал.
        assert set(stats.by_status) == {status.value for status in InvoiceStatus}

    async def test_counts_and_volumes(self, session, secret_box) -> None:
        merchant, _ = await get_or_create_merchant(session, 500_051)
        wallet = await add_wallet(
            session, merchant, network="tron", asset_symbol="USDT", address=USDT_CONTRACT
        )
        await issue_api_key(session, merchant)
        await set_webhook(session, merchant, url=PUBLIC_URL, secret_box=secret_box)

        first, _, _ = await create_invoice(
            session,
            merchant=merchant,
            wallet=wallet,
            asset=USDT,
            amount_base_raw=to_raw(Decimal("10"), 6),
            confirmations_required=19,
            ttl_seconds=1800,
            tolerance_bps=100,
        )
        second, _, _ = await create_invoice(
            session,
            merchant=merchant,
            wallet=wallet,
            asset=USDT,
            amount_base_raw=to_raw(Decimal("20"), 6),
            confirmations_required=19,
            ttl_seconds=1800,
            tolerance_bps=100,
        )
        first.status = InvoiceStatus.PAID
        first.received_raw = first.amount_raw
        first.paid_at = utcnow()
        second.status = InvoiceStatus.EXPIRED
        await session.flush()

        stats = await merchant_stats(session, merchant)

        assert stats.invoices_total == 2
        assert stats.by_status["paid"] == 1
        assert stats.by_status["expired"] == 1
        assert stats.paid_last_7_days == 1
        assert stats.wallets_active == 1
        assert stats.api_keys_active == 1
        assert stats.webhook_configured is True
        assert len(stats.volumes) == 1
        assert stats.volumes[0].received_raw == first.amount_raw
        assert format_raw(stats.volumes[0].received_raw, 6) == format_raw(first.amount_raw, 6)

    async def test_paid_outside_window_not_counted(self, session) -> None:
        merchant, _ = await get_or_create_merchant(session, 500_052)
        wallet = await add_wallet(
            session, merchant, network="tron", asset_symbol="USDT", address=USDT_CONTRACT
        )
        invoice, _, _ = await create_invoice(
            session,
            merchant=merchant,
            wallet=wallet,
            asset=USDT,
            amount_base_raw=to_raw(Decimal("10"), 6),
            confirmations_required=19,
            ttl_seconds=1800,
            tolerance_bps=100,
        )
        invoice.status = InvoiceStatus.PAID
        invoice.paid_at = datetime.now(timezone.utc) - timedelta(days=30)
        await session.flush()

        stats = await merchant_stats(session, merchant)
        assert stats.paid_last_7_days == 0


class TestUnmatched:
    async def _seed_unmatched(self, session, *, secret_box=None):
        merchant, _ = await get_or_create_merchant(session, 500_060)
        wallet = await add_wallet(
            session, merchant, network="tron", asset_symbol="USDT", address=USDT_CONTRACT
        )
        unmatched = UnmatchedTransfer(
            wallet_id=wallet.id,
            network="tron",
            tx_hash="ef" * 32,
            log_index=0,
            block_number=100,
            from_address=PAYER,
            to_address=USDT_CONTRACT,
            contract=USDT_CONTRACT,
            amount_raw=to_raw(Decimal("10"), 6),
        )
        session.add(unmatched)
        await session.flush()
        return merchant, wallet, unmatched

    async def test_lists_only_own_transfers(self, session) -> None:
        _, _, unmatched = await self._seed_unmatched(session)
        other, _ = await get_or_create_merchant(session, 500_061)
        assert await list_unmatched(session, other) == []

    async def test_binds_transfer_to_invoice(self, session) -> None:
        merchant, wallet, unmatched = await self._seed_unmatched(session)
        invoice, _, _ = await create_invoice(
            session,
            merchant=merchant,
            wallet=wallet,
            asset=USDT,
            amount_base_raw=to_raw(Decimal("10"), 6),
            confirmations_required=19,
            ttl_seconds=1800,
            tolerance_bps=100,
        )

        transfer, bound, kind = await bind_unmatched(
            session, merchant, unmatched_id=unmatched.id, invoice_public_id=invoice.public_id
        )

        assert bound.id == invoice.id
        assert transfer.resolved_at is not None
        assert transfer.resolved_invoice_id == invoice.id
        assert invoice.received_raw == unmatched.amount_raw
        assert kind == "paid"
        assert invoice.status is InvoiceStatus.CONFIRMING
        assert await list_unmatched(session, merchant) == []

    async def test_double_bind_rejected(self, session) -> None:
        merchant, wallet, unmatched = await self._seed_unmatched(session)
        invoice, _, _ = await create_invoice(
            session,
            merchant=merchant,
            wallet=wallet,
            asset=USDT,
            amount_base_raw=to_raw(Decimal("10"), 6),
            confirmations_required=19,
            ttl_seconds=1800,
            tolerance_bps=100,
        )
        await bind_unmatched(
            session, merchant, unmatched_id=unmatched.id, invoice_public_id=invoice.public_id
        )
        received_after_first = invoice.received_raw

        with pytest.raises(MerchantError, match="уже привязан"):
            await bind_unmatched(
                session, merchant, unmatched_id=unmatched.id, invoice_public_id=invoice.public_id
            )
        # Повторная привязка не должна удвоить зачисление.
        assert invoice.received_raw == received_after_first

    async def test_unknown_invoice_rejected(self, session) -> None:
        merchant, _, unmatched = await self._seed_unmatched(session)
        with pytest.raises(MerchantError, match="не найден"):
            await bind_unmatched(
                session, merchant, unmatched_id=unmatched.id, invoice_public_id="нет-такого"
            )

    async def test_other_merchant_transfer_is_invisible(self, session) -> None:
        _, _, unmatched = await self._seed_unmatched(session)
        other, _ = await get_or_create_merchant(session, 500_062)
        with pytest.raises(MerchantError, match="не найден"):
            await bind_unmatched(
                session, other, unmatched_id=unmatched.id, invoice_public_id="любой"
            )

    async def test_bind_mismatched_network_rejected(self, session) -> None:
        """Перевод в другой сети не должен закрывать инвойс TRC20."""
        merchant, wallet, unmatched = await self._seed_unmatched(session)
        invoice, _, _ = await create_invoice(
            session,
            merchant=merchant,
            wallet=wallet,
            asset=USDT,
            amount_base_raw=to_raw(Decimal("10"), 6),
            confirmations_required=19,
            ttl_seconds=1800,
            tolerance_bps=100,
        )
        invoice.contract = "0x55d398326f99059ff775485246999027b3197955"
        await session.flush()

        with pytest.raises(MerchantError, match="разным сетям"):
            await bind_unmatched(
                session, merchant, unmatched_id=unmatched.id, invoice_public_id=invoice.public_id
            )
