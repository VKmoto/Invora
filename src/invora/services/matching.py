"""Сопоставление входящего перевода с инвойсом.

Порядок решений — от строгого к мягкому, ровно как в `record_transfer`:
  1. контракт не из whitelist   → отклоняем: на Tron полно фейковых «USDT»;
  2. получатель не наш адрес     → отклоняем (address poisoning);
  3. такой лог уже обработан     → дубликат, выходим (идемпотентность);
  4. номер инвойса в комментарии → привязываем: плательщик сам назвал заказ;
  5. точное совпадение суммы     → привязываем (основной путь);
  6. комментарий и сумма против друг друга → в очередь ручной привязки:
     одно из двух написано ошибочно, угадывать нельзя;
  7. ровно один активный инвойс  → привязываем любую сумму: неоднозначности
     нет, а недоплата должна стать `partial`, а не потеряться;
  8. иначе                       → в очередь несопоставленных, не теряем.

Шаг 8 обязателен: плательщик может округлить сумму, и такой платёж нельзя
ни зачислить наугад, ни выбросить.
"""

from __future__ import annotations

import enum
from dataclasses import dataclass
from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from invora.core.assets import NATIVE_SYMBOLS
from invora.core.money import classify_payment, covers_invoice
from invora.db.models import (
    ACTIVE_INVOICE_STATUSES,
    Invoice,
    InvoiceStatus,
    Transaction,
    TransactionStatus,
    UnmatchedTransfer,
    Wallet,
    utcnow,
)
from invora.services.invoices import transition


class MatchKind(str, enum.Enum):
    MATCHED = "matched"
    UNMATCHED = "unmatched"
    DUPLICATE = "duplicate"
    REJECTED = "rejected"


@dataclass(frozen=True, slots=True)
class MatchOutcome:
    kind: MatchKind
    invoice_id: int | None = None
    reason: str = ""

    @property
    def handled(self) -> bool:
        return self.kind is not MatchKind.UNMATCHED


async def _already_recorded(session: AsyncSession, tx_hash: str, log_index: int) -> bool:
    """Перевод уже зачислен в инвойс (таблица транзакций).

    Отдельно от `_already_seen`, и это не дублирование. При РУЧНОЙ привязке
    нас интересует ровно одно: не зачислен ли перевод уже. Сама очередь
    ручной привязки при этом содержит тот перевод, который мы привязываем,
    поэтому учитывать её здесь было бы ошибкой — привязка отвергалась бы
    всегда. Проверено: тесты ручной привязки падают с NameError, если
    подставить сюда проверку обеих таблиц.
    """
    found = await session.scalar(
        select(Transaction.id)
        .where(
            Transaction.tx_hash == tx_hash, Transaction.log_index == log_index
        )
        .limit(1)
    )
    return found is not None


async def _already_seen(session: AsyncSession, tx_hash: str, log_index: int) -> bool:
    """Перевод уже обработан — в инвойсе ИЛИ в очереди ручной привязки.

    Проверять только таблицу транзакций нельзя. Несопоставленный перевод живёт
    в `unmatched_transfers`, поэтому при повторном чтении того же диапазона
    вторая вставка нарушила бы уникальность пары (хеш транзакции, индекс лога):
    проход падал бы с IntegrityError, и матчер перестал бы работать вовсе —
    выглядя при этом работающим.

    Повторное чтение диапазона — не крайний случай, а штатный режим: окно
    чтения перекрывается назад, чтобы поймать переводы, появившиеся в индексе
    с опозданием. Проверено тестом: без этой проверки падение воспроизводится.
    """
    if await _already_recorded(session, tx_hash, log_index):
        return True
    in_unmatched = await session.scalar(
        select(UnmatchedTransfer.id)
        .where(
            UnmatchedTransfer.tx_hash == tx_hash,
            UnmatchedTransfer.log_index == log_index,
        )
        .limit(1)
    )
    return in_unmatched is not None


async def record_native_transfer(
    session: AsyncSession,
    *,
    wallet: Wallet,
    event,
    now: datetime | None = None,
) -> MatchOutcome:
    """Записать нативный перевод (монеты сети) в очередь ручной привязки.

    Зачислить его нельзя: в реестре активов такого контракта нет, и принимать
    плату монетами сети мы не умеем. Но и молчать нельзя. Проверено на живом
    платеже: плательщик отправил TRX вместо USDT на точную сумму инвойса,
    деньги ушли на адрес приёма, а сервис не сказал об этом НИЧЕГО — инвойс
    остался неоплаченным, в очереди ручной привязки ничего не появилось,
    в логе тоже. Мерчант видел «деньги не пришли», хотя деньги пришли.
    Ошибка плательщика опаснее самой себя, когда о ней никто не узнаёт.

    Лишний повод не молчать: у получателя нет ключей, поэтому вернуть перевод
    он не может. Единственное, что можно сделать, — сказать о нём.
    """
    current = now or datetime.now(timezone.utc)  # noqa: F841 — отметка времени
    if event.to_address != wallet.address_norm:
        return MatchOutcome(
            kind=MatchKind.REJECTED,
            reason=f"получатель {event.to_address} не совпадает с кошельком {wallet.address_norm}",
        )
    if await _already_seen(session, event.tx_hash, event.log_index):
        return MatchOutcome(
            kind=MatchKind.DUPLICATE, reason="перевод уже обработан ранее"
        )

    symbol = NATIVE_SYMBOLS.get(event.network, event.contract.upper())
    invoices = await _active_invoices(session, wallet.id)
    exact = next((inv for inv in invoices if inv.amount_raw == event.amount_raw), None)
    if exact is not None:
        reason = (
            f"похоже, плательщик отправил {symbol} вместо токена: сумма "
            f"совпадает с инвойсом #{exact.id} до последней цифры. "
            "Вернуть перевод нельзя — у сервиса нет ключей от адреса"
        )
    else:
        reason = (
            f"перевод {symbol} не является оплатой токеном; активного инвойса "
            f"на сумму {event.amount_raw} нет"
        )

    session.add(
        UnmatchedTransfer(
            wallet_id=wallet.id,
            network=event.network,
            tx_hash=event.tx_hash,
            log_index=event.log_index,
            block_number=event.block_number,
            from_address=event.from_address,
            to_address=event.to_address,
            contract=event.contract,
            amount_raw=event.amount_raw,
            # Комментарий плательщика — единственная подсказка, по которой
            # видно, к какому заказу относились деньги. У перевода монеты сети
            # он есть не везде (в TON и Solana есть, в Tron и EVM нет), но
            # терять его там, где он пришёл, нельзя.
            comment=(getattr(event, "comment", None) or "").strip() or None,
        )
    )
    await session.flush()
    return MatchOutcome(kind=MatchKind.UNMATCHED, reason=reason)


def _referenced_invoice(invoices: list[Invoice], comment: str | None) -> Invoice | None:
    """Инвойс, номер которого плательщик назвал в комментарии к переводу.

    Сравнение идёт по вхождению номера в текст, а не по строгому формату.
    Причина: люди пишут по-разному — «Ref#ch35YTEYb», «заказ ch35YTEYb»,
    «ch35YTEYb». Требовать один формат значило бы не понять плательщика там,
    где он всё сделал правильно.

    Номер инвойса короткий и случайный, поэтому случайное совпадение в тексте
    маловероятно. И даже при совпадении это не беда: привязка возможна только
    к АКТИВНОМУ инвойсу ЭТОГО кошелька.
    """
    if not comment:
        return None
    text = comment.lower()
    for invoice in invoices:
        public_id = (invoice.public_id or "").lower()
        if public_id and public_id in text:
            return invoice
    return None


async def _queue_unmatched(
    session: AsyncSession,
    *,
    wallet: Wallet,
    event,
    reason: str,
) -> MatchOutcome:
    """Отправить перевод в очередь ручной привязки.

    Отдельной функцией, потому что причин попасть в неё несколько: нет
    подходящего инвойса, противоречие между комментарием и суммой. Поведение
    при этом одно и то же, и повторять вставку в трёх местах не нужно.
    """
    session.add(
        UnmatchedTransfer(
            wallet_id=wallet.id,
            network=event.network,
            tx_hash=event.tx_hash,
            log_index=event.log_index,
            block_number=event.block_number,
            from_address=event.from_address,
            to_address=event.to_address,
            contract=event.contract,
            amount_raw=event.amount_raw,
            # Подсказка для ручной привязки: плательщик мог написать номер
            # заказа в комментарии. Терять её нельзя — именно по ней мерчант
            # и поймёт, к какому заказу отнести деньги.
            #
            # Комментарий из одних пробелов — это отсутствие комментария:
            # иначе в интерфейсе появилась бы пустая строка с подсказкой.
            comment=(getattr(event, "comment", None) or "").strip() or None,
        )
    )
    await session.flush()
    return MatchOutcome(kind=MatchKind.UNMATCHED, reason=reason)


async def _active_invoices(session: AsyncSession, wallet_id: int) -> list[Invoice]:
    result = await session.execute(
        select(Invoice).where(
            Invoice.wallet_id == wallet_id,
            Invoice.status.in_(ACTIVE_INVOICE_STATUSES),
        )
    )
    return list(result.scalars().all())


async def _apply_amounts(session: AsyncSession, invoice: Invoice) -> str:
    """Пересчитать состояние инвойса по накопленной сумме.

    Статус `paid` здесь не выставляется: до подтверждений платёж может
    откатиться из-за реорга. За это отвечает confirmer.
    Переходы идут через `transition`, чтобы каждый попал в журнал.
    """
    kind = classify_payment(invoice.received_raw, invoice.amount_raw, invoice.tolerance_bps)
    if kind == "partial":
        await transition(
            session, invoice, InvoiceStatus.PARTIAL, reason="получена часть суммы"
        )
    elif kind in ("paid", "overpaid"):
        invoice.overpaid_raw = max(0, invoice.received_raw - invoice.amount_raw)
        await transition(
            session,
            invoice,
            InvoiceStatus.CONFIRMING,
            reason=f"сумма получена ({kind}), ожидаем подтверждений",
        )
    return kind


async def record_transfer(
    session: AsyncSession,
    *,
    wallet: Wallet,
    event,
    expected_contract: str,
    now: datetime | None = None,
) -> MatchOutcome:
    """Обработать один нормализованный перевод."""
    current = now or datetime.now(timezone.utc)

    # 1. Whitelist контракта.
    if expected_contract and event.contract.lower() != expected_contract.lower():
        return MatchOutcome(
            kind=MatchKind.REJECTED,
            reason=f"контракт {event.contract} не соответствует ожидаемому {expected_contract}",
        )

    # Получатель должен быть именно нашим адресом в канонической форме.
    if event.to_address != wallet.address_norm:
        return MatchOutcome(
            kind=MatchKind.REJECTED,
            reason=f"получатель {event.to_address} не совпадает с кошельком {wallet.address_norm}",
        )

    # 2. Идемпотентность.
    if await _already_seen(session, event.tx_hash, event.log_index):
        return MatchOutcome(
            kind=MatchKind.DUPLICATE, reason="перевод уже обработан ранее"
        )

    invoices = await _active_invoices(session, wallet.id)

    # 3. Комментарий к переводу. Самый явный признак из возможных: плательщик
    # САМ назвал инвойс, а не мы угадали его по сумме.
    #
    # Есть не во всех сетях: в TON и Solana комментарий прикладывается
    # к переводу и доезжает, в Tron и EVM его у перевода токена нет вовсе.
    # Поэтому это не замена подбору суммы, а дополнение — и там, где он есть,
    # он надёжнее: сумма зависит от того, введёт ли человек хвост вручную.
    referenced = _referenced_invoice(invoices, getattr(event, "comment", None))
    exact = next((inv for inv in invoices if inv.amount_raw == event.amount_raw), None)

    # 3а. Конфликт признаков разрешается НЕ в пользу одного из них.
    # Комментарий называет один инвойс, а сумма совпала с другим. Одно из двух
    # написано ошибочно, и угадывать здесь нельзя: неверная привязка зачислит
    # деньги не на тот заказ, а это хуже, чем попросить мерчанта подтвердить.
    if referenced is not None and exact is not None and referenced.id != exact.id:
        return await _queue_unmatched(
            session,
            wallet=wallet,
            event=event,
            reason=(
                f"противоречие: в комментарии указан инвойс #{referenced.id}, "
                f"а сумма совпала с инвойсом #{exact.id}. Нужна ручная привязка"
            ),
        )

    matched = referenced
    reason = "номер инвойса указан в комментарии к переводу"

    # 4. Точное совпадение уникальной суммы.
    if matched is None:
        matched = exact
        reason = "точное совпадение уникальной суммы"

    # 5. Мягкий путь: если активный инвойс ровно один, неоднозначности нет.
    # Привязываем любую положительную сумму, чтобы недоплата стала `partial`,
    # а не осела в несопоставленных. Разбор — в docstring модуля.
    if matched is None and len(invoices) == 1:
        matched = invoices[0]
        reason = "единственный активный инвойс — привязка без точного совпадения суммы"

    if matched is None:
        # 6. Не теряем платёж: он попадёт в очередь ручной привязки.
        return await _queue_unmatched(
            session,
            wallet=wallet,
            event=event,
            reason=f"нет активного инвойса на сумму {event.amount_raw}",
        )

    session.add(
        Transaction(
            invoice_id=matched.id,
            wallet_id=wallet.id,
            network=event.network,
            tx_hash=event.tx_hash,
            log_index=event.log_index,
            block_number=event.block_number,
            block_hash=event.block_hash,
            from_address=event.from_address,
            to_address=event.to_address,
            contract=event.contract,
            amount_raw=event.amount_raw,
            confirmations=0,
            status=TransactionStatus.DETECTED,
        )
    )
    matched.received_raw += event.amount_raw
    kind = await _apply_amounts(session, matched)
    await session.flush()
    return MatchOutcome(kind=MatchKind.MATCHED, invoice_id=matched.id, reason=f"{reason} ({kind})")


async def promote_confirmed(
    session: AsyncSession, *, invoice: Invoice, confirmations: int, now: datetime | None = None
) -> bool:
    """Перевести инвойс в `paid`, если набрано достаточно подтверждений."""
    if invoice.status is InvoiceStatus.PAID:
        return False
    if confirmations < invoice.confirmations_required:
        return False
    if not covers_invoice(invoice.received_raw, invoice.amount_raw, invoice.tolerance_bps):
        return False
    await transition(
        session,
        invoice,
        InvoiceStatus.PAID,
        reason=f"подтверждений {confirmations} из {invoice.confirmations_required}",
    )
    invoice.paid_at = now or datetime.now(timezone.utc)
    await session.flush()
    return True


async def revert_transaction(
    session: AsyncSession,
    tx: Transaction,
    *,
    reason: str,
    now: datetime | None = None,
) -> Invoice | None:
    """Откатить перевод из-за реорга и пересчитать инвойс.

    Возвращает инвойс, если его состояние изменилось — вызывающий код обязан
    отправить мерчанту `payment.reverted`: он мог уже выдать товар по
    предыдущему уведомлению.
    """
    if tx.reorged_at is not None:
        return None  # уже откатили, повторный проход не должен списывать дважды

    tx.status = TransactionStatus.REORGED
    tx.reorged_at = now or utcnow()
    tx.confirmations = 0

    invoice = tx.invoice
    if invoice is None:
        await session.flush()
        return None

    was_paid = invoice.status is InvoiceStatus.PAID
    invoice.received_raw = max(0, invoice.received_raw - tx.amount_raw)
    invoice.overpaid_raw = max(0, invoice.received_raw - invoice.amount_raw)

    # Целевой статус определяется тем, что осталось: возможно, инвойс держали
    # и другие переводы, и ронять его в pending не нужно.
    remaining = classify_payment(
        invoice.received_raw, invoice.amount_raw, invoice.tolerance_bps
    )
    if remaining == "partial":
        target = InvoiceStatus.PARTIAL
    elif remaining in ("paid", "overpaid"):
        target = InvoiceStatus.CONFIRMING
    else:
        target = InvoiceStatus.PENDING

    await transition(session, invoice, target, reason=f"реорг: {reason}")
    if was_paid and target is not InvoiceStatus.PAID:
        invoice.paid_at = None
    await session.flush()
    return invoice


async def bind_unmatched_transfer(
    session: AsyncSession,
    *,
    wallet: Wallet,
    unmatched: UnmatchedTransfer,
    invoice: Invoice,
    now: datetime | None = None,
) -> str:
    """Привязать несопоставленный перевод к инвойсу вручную.

    Нужно потому, что плательщик может округлить сумму: автоматически такой
    платёж привязать нельзя (неоднозначно), но и потерять его нельзя — деньги
    уже пришли на адрес мерчанта.

    Возвращает категорию платежа (`partial`, `paid`, `overpaid` или `none`).
    """
    current = now or utcnow()
    if unmatched.resolved_at is not None:
        raise ValueError("этот перевод уже привязан")

    # Тот же лог мог уже попасть в transactions другим путём — тогда
    # повторная привязка удвоила бы зачисление.
    if await _already_recorded(session, unmatched.tx_hash, unmatched.log_index):
        raise ValueError("этот перевод уже учтён в системе")

    session.add(
        Transaction(
            invoice_id=invoice.id,
            wallet_id=wallet.id,
            network=unmatched.network,
            tx_hash=unmatched.tx_hash,
            log_index=unmatched.log_index,
            block_number=unmatched.block_number,
            from_address=unmatched.from_address,
            to_address=unmatched.to_address,
            contract=unmatched.contract,
            amount_raw=unmatched.amount_raw,
            confirmations=0,
            # Привязка ручная: перевод уже в цепи, но подтверждения
            # пересчитает конфирмер на следующем проходе.
            status=TransactionStatus.DETECTED,
        )
    )
    invoice.received_raw += unmatched.amount_raw
    kind = await _apply_amounts(session, invoice)

    unmatched.resolved_invoice_id = invoice.id
    unmatched.resolved_at = current
    await session.flush()
    return kind
