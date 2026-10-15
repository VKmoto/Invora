"""Тесты текстов, клавиатур и проверки настроек бота.

Отдельно проверяется соответствие callback-данных обработчикам: кнопка,
которая ничего не делает, — самая частая и самая незаметная поломка бота.
"""

from __future__ import annotations

import pytest

from invora.bot import keyboards, texts
from invora.bot.app import check_settings
from invora.chains.base import NATIVE_CONTRACT
from invora.core.assets import assets_for_network
from invora.core.config import Settings
from invora.core.security import SecretBox
from invora.db.models import (
    ApiKey,
    DeliveryStatus,
    Merchant,
    MerchantStatus,
    UnmatchedTransfer,
    Wallet,
    WalletMode,
    WebhookDelivery,
    utcnow,
)
from invora.services.merchants import MerchantStats, VolumeLine
from tests.bot_fakes import callback_data_of

USDT = "TR7NHqjeKQxGTCi8q8ZY4pL8otSzgjLj6t"

#: Все callback-данные, которые бот умеет обрабатывать. Список ведётся вручную
#: и намеренно: это спецификация. Если кнопка появится без обработчика или
#: обработчик переименуется, тест ниже это покажет.
HANDLED_CALLBACKS = {
    "menu:main",
    "menu:help",
    "menu:stats",
    "menu:payments",
    "menu:wallets",
    "menu:keys",
    "menu:webhook",
    "menu:unmatched",
    "nav:cancel",
    "wallet:add",
    "wallet:cancel",
    "wallet:net:tron",
    "wallet:net:bsc",
    "wallet:net:ton",
    "wallet:net:solana",
    "wallet:asset:tron:USDT",
    "wallet:disable:1",
    "key:issue",
    "key:revoke:1",
    "hook:set",
    "hook:rotate",
    "hook:show",
    "hook:clear",
    "hook:resend:1",
    "unm:bind:1",
    # Платежи и счета.
    "pay:list:0",
    "pay:list:1",
    "pay:list:2",
    "pay:card:1",
    "pay:find",
    # Тариф и баланс. Пакеты перечислены все: список ведётся вручную и служит
    # спецификацией, поэтому новый пакет обязан здесь появиться.
    "menu:tariff",
    "tariff:pay:crypto:start",
    "tariff:pay:crypto:growth",
    "tariff:pay:crypto:scale",
    "tariff:pay:stars:start",
    "tariff:pay:stars:growth",
    "tariff:pay:stars:scale",
    "tariff:check:start",
    # Тестовый платёж и пример кода.
    "menu:demo",
    "demo:check:1",
    "help:code",
    # Пульт владельца сервиса.
    "admin:main",
    "admin:networks",
    "admin:check",
    "admin:merchants:0",
    "admin:merchants:1",
    "admin:merchant:1",
    "admin:suspend:1",
    "admin:resume:1",
    "admin:apply:suspended:1:0",
    "admin:apply:active:1:0",
    "admin:credit:1",
    "admin:invoices:0",
    "admin:invoices:1",
    "admin:find_invoice",
    "admin:unmatched:0",
    "admin:unmatched:1",
    "admin:unmatched_card:1",
    "admin:bind:1",
    "admin:queue",
    "admin:requeue:1",
    "admin:journal",
    # Наши адреса и деньги бизнеса.
    "admin:vault",
    "admin:vault_add",
    "admin:vault_net:tron",
    "admin:vault_net:bsc",
    "admin:vault_net:ton",
    "admin:vault_net:solana",
    "admin:vault_card:1",
    "admin:vault_credit:1:abcdef123456:0",
    "admin:vault_forget:1",
}

#: Telegram отклоняет кнопку с callback_data длиннее 64 байт.
CALLBACK_LIMIT = 64


def sample_merchant(**overrides) -> Merchant:
    merchant = Merchant(telegram_id=1, title="Бот «Ромашка»")
    merchant.id = 1
    for key, value in overrides.items():
        setattr(merchant, key, value)
    return merchant


def sample_wallet(wallet_id: int = 1, **overrides) -> Wallet:
    wallet = Wallet(
        merchant_id=1,
        network="tron",
        asset="USDT",
        address=USDT,
        address_norm=USDT,
        mode=WalletMode.AMOUNT,
    )
    wallet.id = wallet_id
    wallet.is_active = True
    for key, value in overrides.items():
        setattr(wallet, key, value)
    return wallet


def sample_key(key_id: int = 1, **overrides) -> ApiKey:
    key = ApiKey(merchant_id=1, prefix=f"inv_test_abcdef{key_id}", key_hash="a" * 64)
    key.id = key_id
    key.created_at = utcnow()
    key.last_used_at = None
    key.revoked_at = None
    key.label = None
    for name, value in overrides.items():
        setattr(key, name, value)
    return key


def sample_transfer(transfer_id: int = 1) -> UnmatchedTransfer:
    transfer = UnmatchedTransfer(
        wallet_id=1,
        network="tron",
        tx_hash="ab" * 32,
        log_index=0,
        block_number=100,
        from_address="TXFBqBbqJommqZf7BV8NNYzePh97UmJodJ",
        to_address=USDT,
        contract=USDT,
        amount_raw=10_000_000,
    )
    transfer.id = transfer_id
    return transfer


def sample_delivery(delivery_id: int = 1) -> WebhookDelivery:
    delivery = WebhookDelivery(
        merchant_id=1,
        event_type="payment.confirmed",
        url="https://a.example/hook",
        payload={"invoice_id": "abc"},
        status=DeliveryStatus.FAILED,
        attempt=3,
        next_attempt_at=utcnow(),
        error="получатель ответил 500",
    )
    delivery.id = delivery_id
    return delivery


class TestEscaping:
    def test_merchant_title_is_escaped(self) -> None:
        """Название бота приходит от пользователя и попадает в HTML-сообщение."""
        merchant = sample_merchant(title="<b>злой</b> & <script>")
        text = texts.welcome(merchant, created=False)
        assert "<b>злой</b>" not in text
        assert "&lt;b&gt;" in text
        assert "&amp;" in text

    def test_wallet_address_is_escaped(self) -> None:
        wallet = sample_wallet(address="<img src=x>", address_norm="<img src=x>")
        text = texts.wallets_text([wallet])
        assert "<img" not in text
        assert "&lt;img" in text

    def test_webhook_url_is_escaped(self) -> None:
        """Достаточно экранировать <, > и & — атрибуты из данных не строятся."""
        merchant = sample_merchant(webhook_url="https://a.example/hook?a=1&b=<script>")
        text = texts.webhook_text(merchant, secret=None)
        assert "<script>" not in text
        assert "&lt;script&gt;" in text
        assert "&amp;b=" in text

    def test_key_is_escaped(self) -> None:
        assert "&lt;" in texts.key_issued_text("<ключ>")


class TestFormatting:
    def test_money_uses_asset_precision(self) -> None:
        assert texts.money(10_004_271, 6) == "10.004271"
        assert texts.money(10 * 10**18, 18) == "10.000000000000000000"

    @pytest.mark.parametrize(
        ("value", "expected"),
        [("abc", "abc"), ("abcdefghijklm", "abcdefghij…")],
    )
    def test_short_hash(self, value: str, expected: str) -> None:
        assert texts.short_hash(value, 10) == expected

    def test_welcome_for_new_merchant_describes_next_steps(self) -> None:
        text = texts.welcome(sample_merchant(), created=True)
        assert "не храним" in text
        assert "кошелёк" in text.lower()

    def test_main_summary_points_to_first_step(self) -> None:
        stats = MerchantStats(
            invoices_total=0,
            by_status={},
            paid_last_7_days=0,
            wallets_active=0,
            api_keys_active=0,
            unmatched_open=0,
            webhook_configured=False,
        )
        text = texts.main_menu_summary(stats)
        assert "Начните с добавления кошелька" in text

    def test_main_summary_warns_about_unmatched(self) -> None:
        stats = MerchantStats(
            invoices_total=3,
            by_status={"paid": 1},
            paid_last_7_days=1,
            wallets_active=1,
            api_keys_active=1,
            unmatched_open=2,
            webhook_configured=True,
        )
        assert "Несопоставленных платежей: <b>2</b>" in texts.main_menu_summary(stats)

    def test_stats_shows_volumes(self) -> None:
        stats = MerchantStats(
            invoices_total=5,
            by_status={"paid": 2, "pending": 3},
            paid_last_7_days=1,
            wallets_active=1,
            api_keys_active=1,
            unmatched_open=0,
            webhook_configured=True,
            volumes=[
                VolumeLine(
                    network="tron", asset="USDT", decimals=6, invoices=2, received_raw=20_000_000
                )
            ],
        )
        text = texts.stats_text(stats)
        assert "TRON USDT" in text
        assert "20.000000" in text
        assert "оплачен: 2" in text

    def test_stats_without_payments_says_so(self) -> None:
        stats = MerchantStats(
            invoices_total=0,
            by_status={},
            paid_last_7_days=0,
            wallets_active=0,
            api_keys_active=0,
            unmatched_open=0,
            webhook_configured=False,
        )
        assert "Подтверждённых платежей пока нет" in texts.stats_text(stats)

    def test_stats_hides_empty_stars_section(self) -> None:
        """Раздел звёзд не должен маячить у тех, кто их не принимает."""
        stats = MerchantStats(
            invoices_total=0,
            by_status={},
            paid_last_7_days=0,
            wallets_active=0,
            api_keys_active=0,
            unmatched_open=0,
            webhook_configured=False,
        )
        assert "Telegram Stars" not in texts.stats_text(stats)
        assert "⭐" not in texts.main_menu_summary(stats)

    def test_stats_shows_stars_with_refunds(self) -> None:
        stats = MerchantStats(
            invoices_total=0,
            by_status={},
            paid_last_7_days=0,
            wallets_active=1,
            api_keys_active=1,
            unmatched_open=0,
            webhook_configured=True,
            stars_payments=4,
            stars_net=850,
            stars_refunded=150,
        )
        text = texts.stats_text(stats)
        assert "Telegram Stars" in text
        assert "<b>850</b> ⭐" in text
        assert "возвращено: 150 ⭐" in text
        assert "⭐ Звёзд получено: <b>850</b>" in texts.main_menu_summary(stats)

    def test_wallets_empty_state(self) -> None:
        assert "Пока ни одного" in texts.wallets_text([])

    def test_wallets_marks_original_address_form(self) -> None:
        wallet = sample_wallet(address="41abc", address_norm=USDT)
        assert "исходная форма" in texts.wallets_text([wallet])

    def test_wallet_added_explains_normalization(self) -> None:
        wallet = sample_wallet(address="41abc", address_norm=USDT)
        text = texts.wallet_added_text(wallet)
        assert "канонической форме" in text

    def test_unmatched_empty_state(self) -> None:
        assert "Пусто" in texts.unmatched_text([], {})

    def test_unmatched_explains_why_it_happened(self) -> None:
        text = texts.unmatched_text([sample_transfer()], {1: sample_wallet()})
        assert "округлил сумму" in text
        assert "#1" in text
        assert "10.000000 USDT" in text

    def test_unmatched_shows_the_payer_comment(self) -> None:
        """Комментарий плательщика — главная подсказка при ручной привязке."""
        transfer = sample_transfer()
        transfer.comment = "Ref#ch35YTEYb"
        text = texts.unmatched_text([transfer], {1: sample_wallet()})
        assert "Ref#ch35YTEYb" in text

    def test_unmatched_without_comment_has_no_empty_line(self) -> None:
        transfer = sample_transfer()
        transfer.comment = None
        text = texts.unmatched_text([transfer], {1: sample_wallet()})
        assert "💬" not in text

    def test_unmatched_escapes_the_comment(self) -> None:
        """Комментарий приходит от плательщика, то есть извне.

        Неэкранированный текст сломает разметку сообщения целиком, а в худшем
        случае позволит вставить чужую ссылку в интерфейс мерчанта.
        """
        transfer = sample_transfer()
        transfer.comment = "<a href='https://зло.example'>клик</a>"
        text = texts.unmatched_text([transfer], {1: sample_wallet()})
        assert "<a href" not in text
        assert "&lt;a href" in text

    def test_unmatched_shows_native_coin_not_the_wallet_asset(self) -> None:
        """Монету сети нельзя показывать как актив кошелька.

        В очереди ручной привязки сумма выводится вместе с активом кошелька,
        а кошелёк у нас токен-ный. Без отдельной ветки мерчант прочитал бы
        «10.000000 USDT» там, где пришло 10 TRX, и решил бы, что платёж дошёл.
        Проверено на живом платеже: так и отправили — TRX вместо USDT.
        """
        transfer = sample_transfer()
        transfer.contract = NATIVE_CONTRACT

        text = texts.unmatched_text([transfer], {1: sample_wallet()})

        assert "USDT" not in text, "монета сети показана как токен"
        assert "TRX" in text
        assert "монета сети" in text.lower()

    def test_unmatched_native_explains_it_cannot_be_returned(self) -> None:
        transfer = sample_transfer()
        transfer.contract = NATIVE_CONTRACT
        text = texts.unmatched_text([transfer], {1: sample_wallet()})
        assert "ключей" in text, "не сказано, что вернуть перевод нельзя"

    def test_unmatched_bound_reports_result(self) -> None:
        from invora.db.models import Invoice

        invoice = Invoice(
            merchant_id=1,
            wallet_id=1,
            network="tron",
            asset="USDT",
            contract=USDT,
            decimals=6,
            amount_raw=10_000_000,
            amount_base_raw=10_000_000,
            tail=0,
            status="pending",
            tolerance_bps=100,
            confirmations_required=19,
            received_raw=10_000_000,
            overpaid_raw=0,
            expires_at=utcnow(),
        )
        invoice.id = 1
        invoice.public_id = "abc123"
        text = texts.unmatched_bound_text(sample_transfer(), invoice, "paid")
        assert "инвойс закрыт" in text
        assert "abc123" in text

    def test_help_mentions_signature_and_reorg(self) -> None:
        text = texts.help_text()
        assert "X-Invora-Signature" in text
        assert "payment.reverted" in text
        assert "ровно её" in text


def _payments_callbacks() -> set[str]:
    """Кнопки раздела платежей: список, листание, карточка, поиск."""
    from types import SimpleNamespace

    invoice = SimpleNamespace(
        id=1, public_id="inv_test_0001", asset="USDT", network="tron", decimals=6
    )
    transfer = SimpleNamespace(
        amount_raw=1_000_000,
        tx_hash="ab" * 32,
        status=SimpleNamespace(value="confirmed"),
    )
    row = (invoice, transfer)

    produced: set[str] = set()
    # Одна страница: листания нет.
    produced |= callback_data_of(
        keyboards.payments_menu([row], page=0, pages=1)
    )
    # Середина: обе стрелки.
    produced |= callback_data_of(keyboards.payments_menu([row], page=1, pages=3))
    # Последняя страница: только «назад».
    produced |= callback_data_of(keyboards.payments_menu([row], page=2, pages=3))
    produced |= callback_data_of(keyboards.payments_menu([], page=0, pages=1))
    produced |= callback_data_of(keyboards.invoice_card_menu(invoice_id=1))
    produced |= _tariff_callbacks()
    return produced


def _tariff_callbacks() -> set[str]:
    """Кнопки покупки пакетов: обе оплаты и проверка платежа."""
    from invora.bot import keyboards
    from invora.core.tariffs import PACKAGES

    produced: set[str] = set()
    produced |= callback_data_of(
        keyboards.tariff_menu(
            packages=PACKAGES, can_pay_crypto=True, can_pay_stars=True
        )
    )
    # Ни один способ оплаты не настроен: кнопок быть не должно, но и падать
    # от этого экран не должен.
    produced |= callback_data_of(
        keyboards.tariff_menu(
            packages=PACKAGES, can_pay_crypto=False, can_pay_stars=False
        )
    )
    produced |= callback_data_of(keyboards.topup_menu(package_id="start"))
    produced |= callback_data_of(keyboards.demo_menu(invoice_id=1))
    produced |= callback_data_of(keyboards.help_menu())
    return produced


def _admin_callbacks() -> set[str]:
    """Все кнопки админ-пульта: они тоже обязаны иметь обработчик.

    Пульт — такая же поверхность, как мерчантская, и мёртвая кнопка в нём
    выглядит ровно так же: «бот сломался». Проверка общая, чтобы новую кнопку
    нельзя было добавить без обработчика.
    """
    from invora.bot import admin_keyboards
    from invora.services.admin import (
        FailedDelivery,
        MerchantRow,
        QueueState,
        UnmatchedRow,
    )

    merchant = MerchantRow(
        id=1,
        telegram_id=1,
        title="Клиент",
        status=MerchantStatus.ACTIVE,
        plan="free",
        created_at=utcnow(),
    )
    unmatched = UnmatchedRow(
        id=1,
        merchant_id=1,
        merchant_title="Клиент",
        merchant_telegram_id=1,
        network="tron",
        asset="USDT",
        decimals=6,
        amount_raw=1,
        from_address=USDT,
        tx_hash="ab",
        block_number=1,
        comment=None,
        created_at=utcnow(),
    )
    queue = QueueState(
        pending=0,
        delivered=0,
        failed=1,
        failed_recent=[
            FailedDelivery(
                id=1,
                merchant_id=1,
                merchant_title="Клиент",
                event_type="payment.confirmed",
                attempt=1,
                status_code=500,
                error="ошибка",
                url="https://a.example/hook",
                next_attempt_at=utcnow(),
            )
        ],
    )
    produced: set[str] = set()
    produced |= callback_data_of(admin_keyboards.admin_menu())
    produced |= callback_data_of(admin_keyboards.back_to_admin())
    produced |= callback_data_of(
        admin_keyboards.merchants_list([merchant], page=0, pages=2)
    )
    produced |= callback_data_of(
        admin_keyboards.merchants_list([merchant], page=1, pages=2)
    )
    produced |= callback_data_of(
        admin_keyboards.merchant_card(merchant_id=1, is_active=True, page=0)
    )
    produced |= callback_data_of(
        admin_keyboards.merchant_card(merchant_id=1, is_active=False, page=0)
    )
    produced |= callback_data_of(
        admin_keyboards.confirm_status(merchant_id=1, target="suspended", page=0)
    )
    produced |= callback_data_of(
        admin_keyboards.confirm_status(merchant_id=1, target="active", page=0)
    )
    produced |= callback_data_of(admin_keyboards.networks(heads_loaded=True))
    produced |= callback_data_of(admin_keyboards.invoices_list([], page=0, pages=2))
    produced |= callback_data_of(admin_keyboards.invoices_list([], page=1, pages=2))
    produced |= callback_data_of(
        admin_keyboards.unmatched_list([unmatched], page=0, pages=2)
    )
    produced |= callback_data_of(
        admin_keyboards.unmatched_list([unmatched], page=1, pages=2)
    )
    produced |= callback_data_of(admin_keyboards.unmatched_card(transfer_id=1))
    produced |= callback_data_of(admin_keyboards.bind_prompt(transfer_id=1))
    produced |= callback_data_of(admin_keyboards.queue(queue))
    produced |= _vault_callbacks()
    return produced


def _vault_callbacks() -> set[str]:
    """Кнопки раздела «наши адреса»: тоже обязаны иметь обработчики."""
    from invora.bot import admin_keyboards
    from invora.services.vault import WatchedRow

    row = WatchedRow(
        id=1,
        network="tron",
        address=USDT,
        label="Приём оплат",
        kind="ours",
        is_active=True,
        created_at=utcnow(),
    )
    produced: set[str] = set()
    produced |= callback_data_of(admin_keyboards.vault_list([row]))
    produced |= callback_data_of(admin_keyboards.vault_list([]))
    produced |= callback_data_of(admin_keyboards.vault_networks())
    produced |= callback_data_of(
        admin_keyboards.vault_card(address_id=1, events=[_stub_event()], is_ours=True)
    )
    produced |= callback_data_of(
        admin_keyboards.vault_card(address_id=1, events=[], is_ours=False)
    )
    produced |= callback_data_of(admin_keyboards.vault_kind_prompt(network="tron"))
    return produced


def _stub_event():  # noqa: ANN202 — заглушка события перевода
    """Минимум, нужный клавиатуре: сумма, хеш и номер лога."""
    from types import SimpleNamespace

    return SimpleNamespace(
        amount_raw=1006897, tx_hash="abcdef123456" + "0" * 52, log_index=0
    )


class TestKeyboards:
    def test_main_menu_has_all_sections(self) -> None:
        data = callback_data_of(keyboards.main_menu())
        assert {
            "menu:stats",
            "menu:wallets",
            "menu:keys",
            "menu:webhook",
            "menu:unmatched",
            "menu:help",
        } <= data

    def test_network_choices_offer_every_verified_network(self) -> None:
        """В клавиатуре ровно те сети, активы которых проверены.

        Ожидание берётся из реестра активов, а не из списка сетей в боте:
        иначе проверка сравнивала бы список с самим собой и ничего не ловила.
        """
        from invora.core.assets import VERIFIED_ASSETS

        expected = {f"wallet:net:{asset.network}" for asset in VERIFIED_ASSETS}
        expected.add("wallet:cancel")
        assert callback_data_of(keyboards.network_choices()) == expected

    def test_asset_choices_match_registry(self) -> None:
        data = callback_data_of(keyboards.asset_choices("tron"))
        expected = {
            f"wallet:asset:tron:{asset.symbol}" for asset in assets_for_network("tron")
        }
        assert expected <= data

    def test_keys_menu_hides_revoked(self) -> None:
        keys = [sample_key(1), sample_key(2, revoked_at=utcnow())]
        data = callback_data_of(keyboards.keys_menu(keys))
        assert "key:revoke:1" in data
        assert "key:revoke:2" not in data

    def test_webhook_menu_differs_when_configured(self) -> None:
        without = callback_data_of(keyboards.webhook_menu(sample_merchant()))
        with_url = callback_data_of(
            keyboards.webhook_menu(sample_merchant(webhook_url="https://a.example/hook"))
        )
        assert "hook:set" in without
        assert "hook:clear" not in without
        assert {"hook:set", "hook:clear", "hook:rotate", "hook:show"} <= with_url

    def test_unmatched_menu_has_bind_per_transfer(self) -> None:
        data = callback_data_of(keyboards.unmatched_menu([sample_transfer(1), sample_transfer(2)]))
        assert {"unm:bind:1", "unm:bind:2"} <= data


class TestCallbackConsistency:
    def _all_produced(self) -> set[str]:
        produced: set[str] = set()
        produced |= callback_data_of(keyboards.main_menu())
        produced |= callback_data_of(keyboards.back_to_menu())
        produced |= callback_data_of(keyboards.cancel_only())
        produced |= callback_data_of(keyboards.wallets_menu([sample_wallet()]))
        produced |= callback_data_of(keyboards.network_choices())
        produced |= callback_data_of(keyboards.asset_choices("tron"))
        produced |= callback_data_of(keyboards.keys_menu([sample_key()]))
        produced |= callback_data_of(keyboards.webhook_menu(sample_merchant()))
        produced |= callback_data_of(
            keyboards.webhook_menu(sample_merchant(webhook_url="https://a.example/hook"))
        )
        produced |= callback_data_of(
            keyboards.webhook_menu(
                sample_merchant(webhook_url="https://a.example/hook"),
                [sample_delivery()],
            )
        )
        produced |= callback_data_of(keyboards.unmatched_menu([sample_transfer()]))
        produced |= _payments_callbacks()
        produced |= _admin_callbacks()
        return produced

    def test_every_button_has_a_handler(self) -> None:
        """Кнопка без обработчика выглядит как «бот сломался»."""
        produced = self._all_produced()
        assert produced <= HANDLED_CALLBACKS, (
            f"кнопки без обработчика: {sorted(produced - HANDLED_CALLBACKS)}"
        )

    def test_no_handler_is_orphaned(self) -> None:
        produced = self._all_produced()
        orphans = HANDLED_CALLBACKS - produced
        # menu:help достижим только из главного меню, которое здесь уже
        # собрано, поэтому в списке исключений его быть не должно.
        assert orphans <= {"menu:help"}, f"мёртвые обработчики: {orphans}"

    def test_payments_screen_is_reachable(self) -> None:
        """Экран платежей обязан быть достижим кнопкой.

        Он уже был написан и недостижим: обработчик `menu:payments` жил,
        а кнопки к нему не было ни в одной клавиатуре. Тест следит, чтобы
        это не повторилось ни с этим экраном, ни с новым.
        """
        assert "menu:payments" in callback_data_of(keyboards.main_menu())

    def test_callback_data_fits_telegram_limit(self) -> None:
        too_long = {value for value in self._all_produced() if len(value.encode()) > CALLBACK_LIMIT}
        assert too_long == set(), f"callback_data длиннее {CALLBACK_LIMIT} байт: {too_long}"


class TestCheckSettings:
    def test_reports_missing_token_and_key(self) -> None:
        problems = check_settings(Settings(telegram_bot_token="", secret_key=""))
        assert len(problems) == 2
        assert any("BOT_TOKEN" in problem for problem in problems)
        assert any("SECRET_KEY" in problem for problem in problems)

    def test_reports_invalid_key(self) -> None:
        problems = check_settings(
            Settings(telegram_bot_token="123:abc", secret_key="не-fernet-ключ")
        )
        assert len(problems) == 1
        assert "непригоден" in problems[0]

    def test_accepts_valid_configuration(self) -> None:
        settings = Settings(
            telegram_bot_token="123:abc", secret_key=SecretBox.generate_key()
        )
        assert check_settings(settings) == []
