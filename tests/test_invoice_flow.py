"""Интеграционный тест потока: создание инвойса → сопоставление → подтверждение.

Проверяет связку БД + атрибуция + матчер на настоящей схеме (SQLite), включая
частичный уникальный индекс, который и обеспечивает уникальность суммы.
"""

from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal

from sqlalchemy import func, select

from invora.core.money import to_raw
from invora.db.models import (
    Invoice,
    InvoiceStatus,
    Transaction,
    UnmatchedTransfer,
    Wallet,
)
from invora.services.invoices import create_invoice
from invora.chains.base import NATIVE_CONTRACT
from invora.services.matching import (
    MatchKind,
    promote_confirmed,
    record_native_transfer,
    record_transfer,
)


async def make_invoice(session, merchant, wallet, usdt, amount: str = "10", **kwargs):
    return await create_invoice(
        session,
        merchant=merchant,
        wallet=wallet,
        asset=usdt,
        amount_base_raw=to_raw(Decimal(amount), usdt.decimals),
        confirmations_required=kwargs.pop("confirmations_required", 19),
        ttl_seconds=kwargs.pop("ttl_seconds", 1800),
        tolerance_bps=kwargs.pop("tolerance_bps", 100),
        **kwargs,
    )


class TestCreation:
    async def test_amount_has_unique_tail(self, session, merchant, wallet, usdt) -> None:
        invoice, allocation, created = await make_invoice(session, merchant, wallet, usdt)
        assert created is True
        assert invoice.status is InvoiceStatus.PENDING
        assert 1 <= invoice.tail <= 9999
        assert invoice.amount_raw == invoice.amount_base_raw + invoice.tail
        assert allocation.amount_raw == invoice.amount_raw
        assert invoice.expires_at > datetime.now(timezone.utc)

    async def test_two_invoices_get_different_amounts(
        self, session, merchant, wallet, usdt
    ) -> None:
        first, _, _ = await make_invoice(session, merchant, wallet, usdt)
        second, _, _ = await make_invoice(session, merchant, wallet, usdt)
        # Уникальность суммы — это и есть механизм атрибуции.
        assert first.amount_raw != second.amount_raw
        assert first.public_id != second.public_id

    async def test_idempotency_key_returns_same_invoice(
        self, session, merchant, wallet, usdt
    ) -> None:
        first, _, created_first = await make_invoice(
            session, merchant, wallet, usdt, idempotency_key="key-1"
        )
        second, _, created_second = await make_invoice(
            session, merchant, wallet, usdt, idempotency_key="key-1"
        )
        assert created_first is True
        assert created_second is False
        assert first.id == second.id

    async def test_many_invoices_are_all_distinct(
        self, session, merchant, wallet, usdt
    ) -> None:
        amounts = set()
        for _ in range(25):
            invoice, _, _ = await make_invoice(session, merchant, wallet, usdt)
            amounts.add(invoice.amount_raw)
        assert len(amounts) == 25


class TestMatching:
    async def test_exact_transfer_moves_to_confirming(
        self, session, merchant, wallet, usdt, make_transfer
    ) -> None:
        invoice, _, _ = await make_invoice(session, merchant, wallet, usdt)
        event = make_transfer(invoice.amount_raw)

        outcome = await record_transfer(
            session, wallet=wallet, event=event, expected_contract=usdt.contract
        )

        assert outcome.kind is MatchKind.MATCHED
        assert outcome.invoice_id == invoice.id
        assert invoice.received_raw == invoice.amount_raw
        # `paid` ещё НЕ выставляется: до подтверждений платёж может откатиться.
        assert invoice.status is InvoiceStatus.CONFIRMING

    async def test_transaction_row_is_written(
        self, session, merchant, wallet, usdt, make_transfer
    ) -> None:
        invoice, _, _ = await make_invoice(session, merchant, wallet, usdt)
        await record_transfer(
            session,
            wallet=wallet,
            event=make_transfer(invoice.amount_raw, tx_hash="ab" * 32, log_index=7),
            expected_contract=usdt.contract,
        )
        stored = (await session.execute(select(Transaction))).scalars().one()
        assert stored.tx_hash == "ab" * 32
        assert stored.log_index == 7
        assert stored.amount_raw == invoice.amount_raw

    async def test_duplicate_log_is_ignored(
        self, session, merchant, wallet, usdt, make_transfer
    ) -> None:
        invoice, _, _ = await make_invoice(session, merchant, wallet, usdt)
        event = make_transfer(invoice.amount_raw, tx_hash="cd" * 32, log_index=1)
        await record_transfer(
            session, wallet=wallet, event=event, expected_contract=usdt.contract
        )
        received_after_first = invoice.received_raw

        outcome = await record_transfer(
            session, wallet=wallet, event=event, expected_contract=usdt.contract
        )

        assert outcome.kind is MatchKind.DUPLICATE
        # Повторный лог не должен удвоить зачисление.
        assert invoice.received_raw == received_after_first

    async def test_foreign_contract_is_rejected(
        self, session, merchant, wallet, usdt, make_transfer
    ) -> None:
        # Фейковый «USDT» с похожего контракта не должен закрывать инвойс.
        invoice, _, _ = await make_invoice(session, merchant, wallet, usdt)
        outcome = await record_transfer(
            session,
            wallet=wallet,
            event=make_transfer(invoice.amount_raw, contract="TXFBqBbqJommqZf7BV8NNYzePh97UmJodJ"),
            expected_contract=usdt.contract,
        )
        assert outcome.kind is MatchKind.REJECTED
        assert invoice.received_raw == 0

    async def test_wrong_recipient_is_rejected(
        self, session, merchant, wallet, usdt, make_transfer
    ) -> None:
        invoice, _, _ = await make_invoice(session, merchant, wallet, usdt)
        outcome = await record_transfer(
            session,
            wallet=wallet,
            event=make_transfer(invoice.amount_raw, to_address="TXFBqBbqJommqZf7BV8NNYzePh97UmJodJ"),
            expected_contract=usdt.contract,
        )
        assert outcome.kind is MatchKind.REJECTED
        assert "получатель" in outcome.reason

    async def test_rounded_amount_matches_single_invoice(
        self, session, merchant, wallet, usdt, make_transfer
    ) -> None:
        # Плательщик отправил круглую сумму без хвоста — привязываем, не теряем.
        invoice, _, _ = await make_invoice(session, merchant, wallet, usdt)
        outcome = await record_transfer(
            session,
            wallet=wallet,
            event=make_transfer(invoice.amount_base_raw),
            expected_contract=usdt.contract,
        )
        assert outcome.kind is MatchKind.MATCHED
        assert invoice.status is InvoiceStatus.CONFIRMING

    async def test_partial_payment_sets_partial_status(
        self, session, merchant, wallet, usdt, make_transfer
    ) -> None:
        invoice, _, _ = await make_invoice(session, merchant, wallet, usdt)
        half = invoice.amount_raw // 2
        outcome = await record_transfer(
            session, wallet=wallet, event=make_transfer(half), expected_contract=usdt.contract
        )
        assert outcome.kind is MatchKind.MATCHED
        assert invoice.status is InvoiceStatus.PARTIAL
        assert invoice.received_raw == half

    async def test_ambiguous_amount_goes_to_unmatched(
        self, session, merchant, wallet, usdt, make_transfer
    ) -> None:
        # Два активных инвойса и сумма без хвоста: угадывать нельзя.
        first, _, _ = await make_invoice(session, merchant, wallet, usdt)
        second, _, _ = await make_invoice(session, merchant, wallet, usdt)
        round_amount = first.amount_base_raw
        assert round_amount != first.amount_raw
        assert round_amount != second.amount_raw

        outcome = await record_transfer(
            session,
            wallet=wallet,
            event=make_transfer(round_amount),
            expected_contract=usdt.contract,
        )

        assert outcome.kind is MatchKind.UNMATCHED
        assert first.received_raw == 0
        assert second.received_raw == 0
        count = await session.scalar(select(func.count(UnmatchedTransfer.id)))
        assert count == 1

    async def test_repeated_unmatched_transfer_does_not_break(
        self, session, merchant, wallet, usdt, make_transfer
    ) -> None:
        """Повторная обработка того же перевода не должна ломать запись.

        Окно чтения перекрывается назад — это защита от задержки индекса
        переводов. Значит один и тот же перевод попадает в обработку в каждом
        проходе, пока находится в окне. Для несопоставленного перевода это
        означало бы вторую вставку в очередь ручной привязки, а там
        уникальность пары (хеш транзакции, индекс лога). Проход падал бы
        с нарушением ограничения, и матчер перестал бы работать вовсе —
        при этом выглядел бы работающим.
        """
        first, _, _ = await make_invoice(session, merchant, wallet, usdt)
        await make_invoice(session, merchant, wallet, usdt)
        event = make_transfer(first.amount_base_raw, tx_hash="ef" * 32, log_index=3)

        first_outcome = await record_transfer(
            session, wallet=wallet, event=event, expected_contract=usdt.contract
        )
        second_outcome = await record_transfer(
            session, wallet=wallet, event=event, expected_contract=usdt.contract
        )

        assert first_outcome.kind is MatchKind.UNMATCHED
        assert second_outcome.kind is MatchKind.DUPLICATE
        count = await session.scalar(select(func.count(UnmatchedTransfer.id)))
        assert count == 1, "перевод записан в очередь дважды"

    async def test_overpayment_is_recorded(
        self, session, merchant, wallet, usdt, make_transfer
    ) -> None:
        invoice, _, _ = await make_invoice(session, merchant, wallet, usdt)
        extra = 500_000  # +0.5 USDT
        await record_transfer(
            session,
            wallet=wallet,
            event=make_transfer(invoice.amount_raw + extra),
            expected_contract=usdt.contract,
        )
        assert invoice.overpaid_raw == extra
        assert invoice.status is InvoiceStatus.CONFIRMING


class TestCommentMatching:
    """Комментарий к переводу как признак привязки.

    Есть не во всех сетях: в TON и Solana плательщик может приложить текст
    к переводу, и он доезжает; в Tron и EVM у перевода токена комментария нет
    вовсе. Где он есть, он надёжнее подбора суммы: сумму человек вводит
    руками, а номер заказа — копирует.
    """

    async def test_comment_binds_the_named_invoice(
        self, session, merchant, wallet, usdt, make_transfer
    ) -> None:
        first, _, _ = await make_invoice(session, merchant, wallet, usdt)
        second, _, _ = await make_invoice(session, merchant, wallet, usdt)
        # Сумма не совпадает ни с одним инвойсом — спасает только комментарий.
        amount = first.amount_base_raw // 2
        assert amount not in (first.amount_raw, second.amount_raw)

        outcome = await record_transfer(
            session,
            wallet=wallet,
            event=make_transfer(amount, comment=f"Ref#{second.public_id}"),
            expected_contract=usdt.contract,
        )

        assert outcome.kind is MatchKind.MATCHED
        assert outcome.invoice_id == second.id, "привязано не к тому инвойсу"
        assert first.received_raw == 0

    async def test_real_world_comment_format_is_understood(
        self, session, merchant, wallet, usdt, make_transfer
    ) -> None:
        """Формат взят из живой сети: '91 Telegram Stars \\n\\nRef#ch35YTEYb'.

        Именно так выглядят настоящие комментарии к переводам jetton.
        """
        invoice, _, _ = await make_invoice(session, merchant, wallet, usdt)
        comment = f"91 Telegram Stars \n\nRef#{invoice.public_id}"

        outcome = await record_transfer(
            session,
            wallet=wallet,
            event=make_transfer(invoice.amount_base_raw // 3, comment=comment),
            expected_contract=usdt.contract,
        )

        assert outcome.kind is MatchKind.MATCHED
        assert outcome.invoice_id == invoice.id

    async def test_comment_is_stored_for_manual_resolution(
        self, session, merchant, wallet, usdt, make_transfer
    ) -> None:
        """Подсказка плательщика должна дойти до мерчанта.

        Если платёж не сопоставлен автоматически, номер заказа, написанный
        самим плательщиком, — единственное, по чему мерчант поймёт, куда
        отнести деньги. Потерять его значит заставить человека угадывать.
        """
        await make_invoice(session, merchant, wallet, usdt)
        await make_invoice(session, merchant, wallet, usdt)

        await record_transfer(
            session,
            wallet=wallet,
            event=make_transfer(1, comment="заказ №77, спасибо"),
            expected_contract=usdt.contract,
        )

        stored = (await session.execute(select(UnmatchedTransfer))).scalars().one()
        assert stored.comment == "заказ №77, спасибо"

    async def test_empty_comment_is_stored_as_nothing(
        self, session, merchant, wallet, usdt, make_transfer
    ) -> None:
        """Пробелы вместо комментария — это отсутствие комментария."""
        await make_invoice(session, merchant, wallet, usdt)
        await make_invoice(session, merchant, wallet, usdt)
        await record_transfer(
            session,
            wallet=wallet,
            event=make_transfer(1, comment="   "),
            expected_contract=usdt.contract,
        )
        stored = (await session.execute(select(UnmatchedTransfer))).scalars().one()
        assert not stored.comment

    async def test_comment_on_an_inactive_invoice_is_not_matched(
        self, session, merchant, wallet, usdt, make_transfer
    ) -> None:
        """Истёкший инвойс не притягивает платёж, даже если его назвали.

        Иначе оплата уходила бы в закрытый заказ: деньги пришли бы, а товар
        по ним никто бы не выдал.
        """
        expired, _, _ = await make_invoice(session, merchant, wallet, usdt)
        expired.status = InvoiceStatus.EXPIRED
        await session.flush()

        outcome = await record_transfer(
            session,
            wallet=wallet,
            event=make_transfer(1, comment=f"Ref#{expired.public_id}"),
            expected_contract=usdt.contract,
        )

        assert outcome.kind is MatchKind.UNMATCHED
        assert expired.received_raw == 0

    async def test_conflicting_signals_are_not_guessed(
        self, session, merchant, wallet, usdt, make_transfer
    ) -> None:
        """Противоречие между комментарием и суммой решает человек, а не мы.

        Комментарий называет один инвойс, сумма совпала с другим. Одно из двух
        написано ошибочно, и неверная привязка зачислила бы деньги не на тот
        заказ — это хуже, чем попросить мерчанта подтвердить.
        """
        first, _, _ = await make_invoice(session, merchant, wallet, usdt)
        second, _, _ = await make_invoice(session, merchant, wallet, usdt)

        outcome = await record_transfer(
            session,
            wallet=wallet,
            event=make_transfer(first.amount_raw, comment=f"Ref#{second.public_id}"),
            expected_contract=usdt.contract,
        )

        assert outcome.kind is MatchKind.UNMATCHED
        assert "противоречие" in outcome.reason
        assert first.received_raw == 0 and second.received_raw == 0
        count = await session.scalar(select(func.count(UnmatchedTransfer.id)))
        assert count == 1, "противоречивый перевод не попал в очередь ручной привязки"

    async def test_foreign_invoice_number_is_not_matched(
        self, session, merchant, wallet, usdt, make_transfer
    ) -> None:
        """Чужой номер инвойса ничего не значит."""
        await make_invoice(session, merchant, wallet, usdt)
        outcome = await record_transfer(
            session,
            wallet=wallet,
            event=make_transfer(1, comment="Ref#ZZZZZZZZ"),
            expected_contract=usdt.contract,
        )
        # Единственный активный инвойс притянет платёж мягким путём, но
        # НЕ потому, что номер угадан: причина должна быть про мягкий путь.
        assert "комментари" not in outcome.reason

    async def test_empty_comment_changes_nothing(
        self, session, merchant, wallet, usdt, make_transfer
    ) -> None:
        invoice, _, _ = await make_invoice(session, merchant, wallet, usdt)
        outcome = await record_transfer(
            session,
            wallet=wallet,
            event=make_transfer(invoice.amount_raw, comment="   "),
            expected_contract=usdt.contract,
        )
        assert outcome.kind is MatchKind.MATCHED
        assert outcome.invoice_id == invoice.id

    async def test_comment_is_case_insensitive(
        self, session, merchant, wallet, usdt, make_transfer
    ) -> None:
        invoice, _, _ = await make_invoice(session, merchant, wallet, usdt)
        await make_invoice(session, merchant, wallet, usdt)
        outcome = await record_transfer(
            session,
            wallet=wallet,
            event=make_transfer(1, comment=f"ref#{invoice.public_id.upper()}"),
            expected_contract=usdt.contract,
        )
        assert outcome.invoice_id == invoice.id

    async def test_foreign_wallet_invoice_is_not_matched(
        self, session, merchant, wallet, usdt, make_transfer
    ) -> None:
        """Инвойс другого кошелька не должен притягивать наш перевод."""
        other_wallet = Wallet(
            merchant_id=merchant.id,
            network="tron",
            asset="USDT",
            address="TXFBqBbqJommqZf7BV8NNYzePh97UmJodJ",
            address_norm="TXFBqBbqJommqZf7BV8NNYzePh97UmJodJ",
        )
        session.add(other_wallet)
        await session.flush()
        foreign, _, _ = await make_invoice(session, merchant, other_wallet, usdt)

        outcome = await record_transfer(
            session,
            wallet=wallet,
            event=make_transfer(1, comment=f"Ref#{foreign.public_id}"),
            expected_contract=usdt.contract,
        )

        assert outcome.kind is MatchKind.UNMATCHED
        assert foreign.received_raw == 0


class TestNativeTransfers:
    """Монеты сети вместо токена: не зачисляем, но и не молчим.

    Проверено на живом платеже: плательщик отправил TRX вместо USDT на точную
    сумму инвойса. Деньги ушли на адрес приёма, а сервис не сказал об этом
    ничего — ни в логе, ни в очереди ручной привязки. Мерчант видел «деньги
    не пришли», хотя деньги пришли.
    """

    def native(self, base_event, amount_raw: int):
        from dataclasses import replace

        return replace(
            base_event, contract=NATIVE_CONTRACT, amount_raw=amount_raw, log_index=0
        )

    async def test_exact_amount_is_queued_with_explanation(
        self, session, merchant, wallet, usdt, make_transfer
    ) -> None:
        invoice, _, _ = await make_invoice(session, merchant, wallet, usdt)
        event = self.native(make_transfer(0, tx_hash="ab" * 32), invoice.amount_raw)

        outcome = await record_native_transfer(session, wallet=wallet, event=event)

        assert outcome.kind is MatchKind.UNMATCHED
        assert "TRX" in outcome.reason, "в подсказке нет названия монеты"
        assert f"#{invoice.id}" in outcome.reason, "не сказано, на какой инвойс похоже"

    async def test_invoice_is_not_closed_by_native_transfer(
        self, session, merchant, wallet, usdt, make_transfer
    ) -> None:
        """Главное: монетой сети инвойс закрывать нельзя.

        Даже когда сумма совпадает до последней цифры. Иначе достаточно было бы
        отправить TRX на сумму инвойса, чтобы получить товар, не заплатив USDT.
        """
        invoice, _, _ = await make_invoice(session, merchant, wallet, usdt)
        event = self.native(make_transfer(0, tx_hash="cd" * 32), invoice.amount_raw)

        await record_native_transfer(session, wallet=wallet, event=event)

        assert invoice.received_raw == 0
        assert invoice.status is InvoiceStatus.PENDING

    async def test_stored_with_native_marker(
        self, session, merchant, wallet, usdt, make_transfer
    ) -> None:
        invoice, _, _ = await make_invoice(session, merchant, wallet, usdt)
        event = self.native(make_transfer(0, tx_hash="ef" * 32), invoice.amount_raw)
        await record_native_transfer(session, wallet=wallet, event=event)

        stored = (await session.execute(select(UnmatchedTransfer))).scalars().one()
        assert stored.contract == NATIVE_CONTRACT
        assert stored.amount_raw == invoice.amount_raw
        assert stored.wallet_id == wallet.id

    async def test_repeat_is_ignored(
        self, session, merchant, wallet, usdt, make_transfer
    ) -> None:
        """Окно чтения перекрывается, поэтому повтор — штатный режим."""
        invoice, _, _ = await make_invoice(session, merchant, wallet, usdt)
        event = self.native(make_transfer(0, tx_hash="12" * 32), invoice.amount_raw)

        first = await record_native_transfer(session, wallet=wallet, event=event)
        second = await record_native_transfer(session, wallet=wallet, event=event)

        assert first.kind is MatchKind.UNMATCHED
        assert second.kind is MatchKind.DUPLICATE
        count = await session.scalar(select(func.count(UnmatchedTransfer.id)))
        assert count == 1

    async def test_without_matching_invoice_still_queued(
        self, session, merchant, wallet, usdt, make_transfer
    ) -> None:
        """Перевод без инвойса тоже не должен исчезнуть."""
        invoice, _, _ = await make_invoice(session, merchant, wallet, usdt)
        event = self.native(make_transfer(0, tx_hash="34" * 32), 999_999)

        outcome = await record_native_transfer(session, wallet=wallet, event=event)

        assert outcome.kind is MatchKind.UNMATCHED
        count = await session.scalar(select(func.count(UnmatchedTransfer.id)))
        assert count == 1

    async def test_foreign_recipient_is_rejected(
        self, session, merchant, wallet, usdt, make_transfer
    ) -> None:
        invoice, _, _ = await make_invoice(session, merchant, wallet, usdt)
        base = make_transfer(
            0, tx_hash="56" * 32, to_address="TXFBqBbqJommqZf7BV8NNYzePh97UmJodJ"
        )
        event = self.native(base, invoice.amount_raw)

        outcome = await record_native_transfer(session, wallet=wallet, event=event)

        assert outcome.kind is MatchKind.REJECTED
        count = await session.scalar(select(func.count(UnmatchedTransfer.id)))
        assert count == 0


class TestConfirmation:
    async def test_promotes_only_after_enough_confirmations(
        self, session, merchant, wallet, usdt, make_transfer
    ) -> None:
        invoice, _, _ = await make_invoice(session, merchant, wallet, usdt)
        await record_transfer(
            session,
            wallet=wallet,
            event=make_transfer(invoice.amount_raw),
            expected_contract=usdt.contract,
        )

        assert await promote_confirmed(session, invoice=invoice, confirmations=5) is False
        assert invoice.status is InvoiceStatus.CONFIRMING
        assert invoice.paid_at is None

        assert await promote_confirmed(session, invoice=invoice, confirmations=19) is True
        assert invoice.status is InvoiceStatus.PAID
        assert invoice.paid_at is not None

    async def test_underpaid_invoice_is_not_promoted(
        self, session, merchant, wallet, usdt, make_transfer
    ) -> None:
        invoice, _, _ = await make_invoice(session, merchant, wallet, usdt)
        await record_transfer(
            session,
            wallet=wallet,
            event=make_transfer(invoice.amount_raw // 2),
            expected_contract=usdt.contract,
        )
        assert await promote_confirmed(session, invoice=invoice, confirmations=100) is False
        assert invoice.status is InvoiceStatus.PARTIAL

    async def test_promotion_is_idempotent(
        self, session, merchant, wallet, usdt, make_transfer
    ) -> None:
        invoice, _, _ = await make_invoice(session, merchant, wallet, usdt)
        await record_transfer(
            session,
            wallet=wallet,
            event=make_transfer(invoice.amount_raw),
            expected_contract=usdt.contract,
        )
        assert await promote_confirmed(session, invoice=invoice, confirmations=19) is True
        assert await promote_confirmed(session, invoice=invoice, confirmations=50) is False

    async def test_status_history_is_recorded(
        self, session, merchant, wallet, usdt, make_transfer
    ) -> None:
        from invora.db.models import InvoiceEvent

        invoice, _, _ = await make_invoice(session, merchant, wallet, usdt)
        await record_transfer(
            session,
            wallet=wallet,
            event=make_transfer(invoice.amount_raw),
            expected_contract=usdt.contract,
        )
        await promote_confirmed(session, invoice=invoice, confirmations=19)

        events = (
            (await session.execute(select(InvoiceEvent).order_by(InvoiceEvent.id)))
            .scalars()
            .all()
        )
        transitions = [(event.from_status, event.to_status) for event in events]
        assert (None, "pending") in transitions
        # Каждый переход обязан попадать в журнал, включая первый перевод.
        assert ("pending", "confirming") in transitions
        assert ("confirming", "paid") in transitions


class TestCancellation:
    """Отмена счёта: сумма возвращается в оборот, деньги — граница отмены."""

    async def test_cancelled_amount_is_free_again(
        self, session, merchant, wallet, usdt
    ) -> None:
        """Хвост суммы уникален, пока счёт активен, и отмена его освобождает.

        Без этого счёт с ошибочной суммой занимал бы хвост до истечения срока,
        и клиент, обнаруживший ошибку в заказе, не мог бы выставить новый счёт
        с той же суммой.
        """
        from invora.services.invoices import active_amounts, cancel_invoice

        invoice, _, _ = await make_invoice(session, merchant, wallet, usdt)
        taken = invoice.amount_raw

        await cancel_invoice(session, invoice)

        assert invoice.status is InvoiceStatus.CANCELLED
        assert taken not in await active_amounts(session, wallet.id)

    async def test_repeated_cancel_is_not_an_error(
        self, session, merchant, wallet, usdt
    ) -> None:
        """Повтор запроса не должен отвечать отказом на своё же действие."""
        from invora.services.invoices import cancel_invoice

        invoice, _, _ = await make_invoice(session, merchant, wallet, usdt)

        await cancel_invoice(session, invoice)
        await cancel_invoice(session, invoice)

        assert invoice.status is InvoiceStatus.CANCELLED

    async def test_cancel_is_refused_when_money_is_visible(
        self, session, merchant, wallet, usdt
    ) -> None:
        """`partial` и `confirming` — не отменяемые: платёж уже в пути.

        Отмена разорвала бы связь между переводом и заказом: деньги ушли бы
        в «несопоставленные», а клиент считал бы, что заплатил по счёту.
        """
        import pytest

        from invora.services.invoices import InvoiceError, cancel_invoice

        for status in (InvoiceStatus.PARTIAL, InvoiceStatus.CONFIRMING):
            invoice, _, _ = await make_invoice(session, merchant, wallet, usdt)
            invoice.status = status
            invoice.received_raw = invoice.amount_raw
            await session.flush()

            with pytest.raises(InvoiceError):
                await cancel_invoice(session, invoice)

            assert invoice.status is status

    async def test_paid_invoice_is_never_cancelled(
        self, session, merchant, wallet, usdt
    ) -> None:
        import pytest

        from invora.services.invoices import InvoiceError, cancel_invoice

        invoice, _, _ = await make_invoice(session, merchant, wallet, usdt)
        invoice.status = InvoiceStatus.PAID
        await session.flush()

        with pytest.raises(InvoiceError, match="отменить нельзя"):
            await cancel_invoice(session, invoice)


class TestSchemaConstraints:
    async def test_active_amount_is_unique_per_wallet(
        self, session, merchant, wallet, usdt
    ) -> None:
        """Частичный уникальный индекс должен реально существовать в SQLite.

        Если он не создан, атрибуция по уникальной сумме перестаёт работать
        молча — а это худший вид отказа.
        """
        from sqlalchemy.exc import IntegrityError

        first, _, _ = await make_invoice(session, merchant, wallet, usdt)
        duplicate = Invoice(
            merchant_id=merchant.id,
            wallet_id=wallet.id,
            network="tron",
            asset="USDT",
            contract=usdt.contract,
            decimals=usdt.decimals,
            amount_raw=first.amount_raw,  # та же сумма на том же кошельке
            amount_base_raw=first.amount_base_raw,
            tail=first.tail,
            status=InvoiceStatus.PENDING,
            tolerance_bps=100,
            confirmations_required=19,
            expires_at=first.expires_at,
        )
        session.add(duplicate)
        try:
            await session.flush()
        except IntegrityError:
            return
        raise AssertionError("частичный уникальный индекс не сработал")
