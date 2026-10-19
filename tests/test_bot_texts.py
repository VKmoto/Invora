"""Тесты текстов, клавиатур и проверки настроек бота.

Отдельно проверяется соответствие callback-данных обработчикам: кнопка,
которая ничего не делает, — самая частая и самая незаметная поломка бота.
"""

from __future__ import annotations

import inspect
from functools import lru_cache

import pytest
from aiogram.types import CallbackQuery, InlineKeyboardMarkup, User

from invora.bot import keyboards, texts
from invora.bot.app import check_settings
from invora.chains.base import NATIVE_CONTRACT
from invora.core.assets import assets_for_network
from invora.core.config import Settings
from invora.core.security import SecretBox
from invora.core.tariffs import packages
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

#: Проверки кнопок живут ниже, в `TestCallbackConsistency`: там клавиатуры
#: собираются целиком (`_keyboard_samples`), а их кнопки сверяются с настоящими
#: фильтрами роутеров (`build_router`). Списка callback-данных, написанного
#: руками, здесь больше нет — именно он пропустил кнопку «Начислить пакет»
#: в карточке мерчанта: кнопка была, обработчика не было, а список молчал.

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
        from invora.bot import rich

        text = rich.plain_text(texts.help_screen())
        assert "X-Invora-Signature" in text
        assert "payment.reverted" in text
        assert "ровно её" in text


def _row_stubs():
    """Образцы строк для списочных клавиатур: пульт и наши адреса."""
    from invora.services.admin import (
        FailedDelivery,
        MerchantRow,
        PendingRow,
        QueueState,
        UnmatchedRow,
    )
    from invora.services.vault import WatchedRow

    merchant = MerchantRow(
        id=1,
        telegram_id=1,
        title="Клиент",
        status=MerchantStatus.ACTIVE,
        plan="free",
        created_at=utcnow(),
    )
    # Заявка на модерацию: на неё приходится по две кнопки, и обе обязаны
    # попасть в проверку соответствия обработчикам.
    pending = PendingRow(
        id=1,
        telegram_id=1,
        title="Клиент",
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
    watched = WatchedRow(
        id=1,
        network="tron",
        address=USDT,
        label="Приём оплат",
        kind="ours",
        is_active=True,
        created_at=utcnow(),
    )
    return merchant, pending, unmatched, queue, watched


def _payment_stubs():
    """Образцы строк экрана платежей: счёт и связанный с ним перевод."""
    from types import SimpleNamespace

    invoice = SimpleNamespace(
        id=1, public_id="inv_test_0001", asset="USDT", network="tron", decimals=6
    )
    transfer = SimpleNamespace(
        amount_raw=1_000_000,
        tx_hash="ab" * 32,
        status=SimpleNamespace(value="confirmed"),
    )
    return invoice, (invoice, transfer)


def _vault_event():  # noqa: ANN202 — заглушка события перевода
    """Минимум, нужный клавиатуре: сумма, хеш и номер лога."""
    from types import SimpleNamespace

    return SimpleNamespace(
        amount_raw=1006897, tx_hash="abcdef123456" + "0" * 52, log_index=0
    )


def _keyboard_samples() -> dict[str, tuple[InlineKeyboardMarkup, ...]]:
    """Каждая клавиатура бота, собранная с готовыми аргументами.

    КЛЮЧ — «модуль.функция», и набор ключей сверяется с содержимым модулей
    (`test_every_keyboard_is_checked`), а не ведётся по памяти. Причина
    прозаичная: прежний сторож сравнивал кнопки со списком callback-данных,
    который правился руками, и кнопка «Начислить пакет» в карточке мерчанта
    прожила без обработчика до первого живого нажатия — список про неё просто
    не знал. Теперь клавиатура без образца роняет проверку сразу.

    ВАРИАНТОВ У ОДНОЙ КЛАВИАТУРЫ НЕСКОЛЬКО, и это не избыточность: кнопки
    зависят от состояния (у активного мерчанта «приостановить», у остальных
    «возобновить»; вебхук настроен или нет; есть проваленные доставки или нет).
    Проверяются все ветки — иначе половина кнопок остаётся невидимой сторожу.
    """
    from invora.bot import admin_keyboards

    merchant, pending, unmatched, queue, watched = _row_stubs()
    invoice, payment_row = _payment_stubs()
    catalog = packages()
    configured = sample_merchant(webhook_url="https://a.example/hook")
    #: Секрет есть, адрес сброшен — достижимое состояние после «Отключить».
    secret_only = sample_merchant(webhook_secret_enc="enc")

    def many(*markups: InlineKeyboardMarkup) -> tuple[InlineKeyboardMarkup, ...]:
        return markups

    return {
        "keyboards.main_menu": many(
            keyboards.main_menu(), keyboards.main_menu(admin=True)
        ),
        "keyboards.help_menu": many(keyboards.help_menu()),
        "keyboards.demo_wallets_menu": many(
            keyboards.demo_wallets_menu([sample_wallet()])
        ),
        "keyboards.demo_menu": many(keyboards.demo_menu(invoice_id=1)),
        "keyboards.tariff_menu": many(
            keyboards.tariff_menu(
                packages=catalog, can_pay_crypto=True, can_pay_stars=True
            ),
            # Ни один способ оплаты не настроен: кнопок быть не должно, но
            # и падать от этого экран не должен.
            keyboards.tariff_menu(
                packages=catalog, can_pay_crypto=False, can_pay_stars=False
            ),
        ),
        "keyboards.tariff_networks": many(
            keyboards.tariff_networks(package_id="start", networks=["tron", "bsc"])
        ),
        "keyboards.topup_menu": many(keyboards.topup_menu(package_id="start")),
        "keyboards.payments_menu": many(
            # Одна страница: листания нет.
            keyboards.payments_menu([payment_row], page=0, pages=1),
            # Середина: обе стрелки.
            keyboards.payments_menu([payment_row], page=1, pages=3),
            # Последняя страница: только «назад».
            keyboards.payments_menu([payment_row], page=2, pages=3),
            keyboards.payments_menu([], page=0, pages=1),
        ),
        "keyboards.invoice_wallets_menu": many(
            keyboards.invoice_wallets_menu(
                [
                    sample_wallet(),
                    sample_wallet(
                        2, network="bsc", asset="USDT", address="0x" + "22" * 20
                    ),
                ]
            )
        ),
        "keyboards.invoice_card_menu": many(
            keyboards.invoice_card_menu(invoice_id=invoice.id),
            # Отменяемый счёт — отдельная ветка: у оплаченного счёта кнопки
            # отмены нет, и обе ветки обязаны попасть в проверку.
            keyboards.invoice_card_menu(invoice_id=invoice.id, cancellable=True),
        ),
        "keyboards.invoice_cancel_confirm": many(
            keyboards.invoice_cancel_confirm(invoice_id=invoice.id)
        ),
        "keyboards.back_to_menu": many(keyboards.back_to_menu()),
        "keyboards.cancel_only": many(keyboards.cancel_only()),
        "keyboards.wallets_menu": many(keyboards.wallets_menu([sample_wallet()])),
        "keyboards.network_choices": many(keyboards.network_choices()),
        "keyboards.asset_choices": many(keyboards.asset_choices("tron")),
        "keyboards.keys_menu": many(
            keyboards.keys_menu([sample_key(1), sample_key(2, revoked_at=utcnow())])
        ),
        "keyboards.webhook_menu": many(
            keyboards.webhook_menu(sample_merchant()),
            keyboards.webhook_menu(configured),
            keyboards.webhook_menu(configured, [sample_delivery()]),
            # Секрет есть, URL сброшен: в этом состоянии тоже есть кнопки,
            # и «Показать секрет» среди них. Без этой ветки проверка
            # «обработчик без кнопки» объявляла её сиротой, хотя кнопка
            # просто не попадала в выборку.
            keyboards.webhook_menu(secret_only),
        ),
        "keyboards.unmatched_menu": many(
            keyboards.unmatched_menu([sample_transfer(1), sample_transfer(2)])
        ),
        # Экран заявки: четыре состояния кнопки входа (пустая/заполненная ×
        # ждёт/отклонена) и два вида отправки. Все они должны попасть
        # в проверку, иначе «кнопка без обработчика» не увидит новых кнопок.
        "keyboards.application_entry": many(
            keyboards.application_entry(filled=False, rejected=False),
            keyboards.application_entry(filled=True, rejected=False),
            keyboards.application_entry(filled=False, rejected=True),
            keyboards.application_entry(filled=True, rejected=True),
        ),
        "keyboards.application_menu": many(
            keyboards.application_menu(submitted=False),
            keyboards.application_menu(submitted=True),
        ),
        "keyboards.application_prompt": many(keyboards.application_prompt()),
        "keyboards.support_button": many(keyboards.support_button()),
        "admin_keyboards.admin_menu": many(
            admin_keyboards.admin_menu(),
            admin_keyboards.admin_menu(has_merchants=False),
            # Счётчик заявок: подпись кнопки меняется, и вариант с ненулевым
            # счётчиком обязан попасть в проверку так же, как нулевой.
            admin_keyboards.admin_menu(pending_total=3),
        ),
        "admin_keyboards.pending_list": many(
            admin_keyboards.pending_list([pending], page=0, pages=2),
            admin_keyboards.pending_list([pending], page=1, pages=2),
            admin_keyboards.pending_list([], page=0, pages=1),
        ),
        "admin_keyboards.reject_prompt": many(admin_keyboards.reject_prompt()),
        "admin_keyboards.pending_jump": many(admin_keyboards.pending_jump()),
        "admin_keyboards.write_prompt": many(
            admin_keyboards.write_prompt(merchant_id=1)
        ),
        "admin_keyboards.invoices_list": many(
            admin_keyboards.invoices_list([], page=0, pages=2),
            admin_keyboards.invoices_list([], page=1, pages=2),
        ),
        "admin_keyboards.unmatched_list": many(
            admin_keyboards.unmatched_list([unmatched], page=0, pages=2),
            admin_keyboards.unmatched_list([unmatched], page=1, pages=2),
        ),
        "admin_keyboards.unmatched_card": many(
            admin_keyboards.unmatched_card(transfer_id=1)
        ),
        "admin_keyboards.bind_prompt": many(
            admin_keyboards.bind_prompt(transfer_id=1)
        ),
        "admin_keyboards.queue": many(admin_keyboards.queue(queue)),
        "admin_keyboards.package_choice": many(
            admin_keyboards.package_choice(merchant_id=1)
        ),
        "admin_keyboards.merchants_list": many(
            admin_keyboards.merchants_list([merchant], page=0, pages=2),
            admin_keyboards.merchants_list([merchant], page=1, pages=2),
        ),
        "admin_keyboards.merchant_card": many(
            admin_keyboards.merchant_card(merchant_id=1, is_active=True, page=0),
            admin_keyboards.merchant_card(merchant_id=1, is_active=False, page=0),
        ),
        "admin_keyboards.confirm_status": many(
            admin_keyboards.confirm_status(merchant_id=1, target="suspended", page=0),
            admin_keyboards.confirm_status(merchant_id=1, target="active", page=0),
        ),
        "admin_keyboards.networks": many(
            admin_keyboards.networks(heads_loaded=True),
            admin_keyboards.networks(heads_loaded=False),
        ),
        "admin_keyboards.back_to_admin": many(admin_keyboards.back_to_admin()),
        "admin_keyboards.vault_list": many(
            admin_keyboards.vault_list([watched]), admin_keyboards.vault_list([])
        ),
        "admin_keyboards.vault_networks": many(admin_keyboards.vault_networks()),
        "admin_keyboards.vault_card": many(
            admin_keyboards.vault_card(
                address_id=1, events=[_vault_event()], is_ours=True
            ),
            admin_keyboards.vault_card(address_id=1, events=[], is_ours=False),
        ),
        "admin_keyboards.vault_kind_prompt": many(
            admin_keyboards.vault_kind_prompt(network="tron")
        ),
    }


def _keyboards_in_modules() -> set[str]:
    """Имена всех клавиатур: публичная функция модуля, отдающая разметку.

    Правило простое и проверяемое: клавиатура — это функция из модуля клавиатур,
    которая возвращает `InlineKeyboardMarkup`. Ничего не нужно помнить и нечего
    обновлять вручную — новая клавиатура попадает в этот перечень сама.
    """
    from invora.bot import admin_keyboards

    found: set[str] = set()
    for module in (keyboards, admin_keyboards):
        short = module.__name__.rsplit(".", 1)[-1]
        for name, member in vars(module).items():
            if name.startswith("_") or not inspect.isfunction(member):
                continue
            if member.__module__ != module.__name__:
                continue
            returns = inspect.signature(member).return_annotation
            if returns is InlineKeyboardMarkup or returns == "InlineKeyboardMarkup":
                found.add(f"{short}.{name}")
    return found


@lru_cache(maxsize=1)
def _bot_router():
    """Дерево роутеров бота, собранное один раз.

    Собирается один раз не для скорости: aiogram запрещает включать один и тот
    же роутер в двух родителей, а `build_router` включает МОДУЛЬНЫЕ роутеры,
    то есть второй вызов падает. Один раз на процесс — ровно то, что нужно.
    """
    from invora.bot.handlers import build_router

    return build_router()


def _callback_handlers() -> list:
    """Обработчики callback-запросов из дерева роутеров бота.

    Берутся НАСТОЯЩИЕ фильтры, а не список строк: тогда «у кнопки есть
    обработчик» проверяется тем же механизмом, что и в работе бота. Список,
    написанный руками, расходится с кодом молча — и расходится именно в тот
    момент, когда появляется новая кнопка, то есть когда проверка и нужна.
    """
    handlers: list = []
    stack = [_bot_router()]
    while stack:
        router = stack.pop()
        observer = router.observers.get("callback_query")
        if observer is not None:
            handlers.extend(observer.handlers)
        stack.extend(router.sub_routers)
    return handlers


def _state_candidates() -> list[str | None]:
    """Состояния, в которых может прийти нажатие.

    Часть кнопок живёт в сценариях ввода (выбор сети кошелька, выбор актива),
    а их обработчики отбираются по состоянию диалога. Без перебора состояний
    исправный обработчик выглядел бы отсутствующим, и сторож ругался бы
    на рабочий код — то есть его перестали бы читать.
    """
    from invora.bot import states

    names: list[str | None] = [None]
    for member in vars(states).values():
        if not isinstance(member, type) or member.__module__ != states.__name__:
            continue
        names.extend(getattr(member, "__all_states_names__", ()))
    return names


async def _callbacks_without_handler(callbacks: set[str]) -> set[str]:
    """Кнопки, нажатие которых не подхватывает ни один обработчик."""
    handlers = _callback_handlers()
    states_list = _state_candidates()
    missing: set[str] = set()
    for data in sorted(callbacks):
        event = CallbackQuery(
            id="1",
            from_user=User(id=1, is_bot=False, first_name="Проверка"),
            chat_instance="1",
            data=data,
        )
        answered = False
        # Состояние перебирается только после «обычного» нажатия: у большинства
        # кнопок его нет, и платить за них перебором незачем.
        for raw_state in states_list:
            for handler in handlers:
                matched, _ = await handler.check(event, raw_state=raw_state)
                if matched:
                    answered = True
                    break
            if answered:
                break
        if not answered:
            missing.add(data)
    return missing


def _filter_literals() -> set[str]:
    """Литералы callback-данных из фильтров обработчиков.

    MagicFilter не показывает свои значения публично, поэтому читаются
    операции: `F.data == "…"` кладёт строку в операцию сравнения, а
    `F.data.startswith(…)` — в операцию вызова. Сложнее этих двух фильтров
    в проекте нет, а если появится, он просто не попадёт в проверку:
    ложной тревоги сторож не поднимает.
    """
    literals: set[str] = set()
    for handler in _callback_handlers():
        for event_filter in handler.filters or ():
            operations = getattr(event_filter.magic, "_operations", ()) or ()
            for operation in operations:
                right = getattr(operation, "right", None)
                if isinstance(right, str):
                    literals.add(right)
                for argument in getattr(operation, "args", ()) or ():
                    if isinstance(argument, str):
                        literals.add(argument)
    return literals


class TestCallbackConsistency:
    """У каждой кнопки есть обработчик, и у каждого обработчика — кнопка.

    Проверка идёт против НАСТОЯЩИХ фильтров роутеров и против ВСЕХ клавиатур
    модулей. Прежний сторож сравнивал кнопки со списком, который правился
    руками; список молчал, и кнопка «Начислить пакет» в карточке мерчанта
    работала вхолостую. Сторож обязан ловить такую поломку сам, а не после
    того, как её найдёт живой человек.
    """

    def _all_produced(self) -> set[str]:
        produced: set[str] = set()
        for markups in _keyboard_samples().values():
            for markup in markups:
                produced |= callback_data_of(markup)
        return produced

    def test_every_keyboard_is_checked(self) -> None:
        """Перечень клавиатур берётся из модулей, а не из этого файла."""
        missing = sorted(_keyboards_in_modules() - set(_keyboard_samples()))
        assert missing == [], f"клавиатуры без проверки кнопок: {missing}"

    async def test_every_button_has_a_handler(self) -> None:
        """Кнопка без обработчика выглядит как «бот сломался»."""
        missing = await _callbacks_without_handler(self._all_produced())
        assert missing == set(), f"кнопки без обработчика: {sorted(missing)}"

    def test_no_handler_is_orphaned(self) -> None:
        """Обработчик, к которому не ведёт ни одна кнопка, — тоже поломка."""
        produced = self._all_produced()
        orphans = {
            literal
            for literal in _filter_literals()
            if not any(data == literal or data.startswith(literal) for data in produced)
        }
        assert orphans == set(), f"обработчики без кнопки: {sorted(orphans)}"

    def test_payments_screen_is_reachable(self) -> None:
        """Экран платежей обязан быть достижим кнопкой.

        Он уже был написан и недостижим: обработчик `menu:payments` жил,
        а кнопки к нему не было ни в одной клавиатуре. Тест следит, чтобы
        это не повторилось ни с этим экраном, ни с новым.
        """
        assert "menu:payments" in self._all_produced()

    def test_callback_data_fits_telegram_limit(self) -> None:
        too_long = {
            value
            for value in self._all_produced()
            if len(value.encode()) > CALLBACK_LIMIT
        }
        assert too_long == set(), (
            f"callback_data длиннее {CALLBACK_LIMIT} байт: {too_long}"
        )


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
