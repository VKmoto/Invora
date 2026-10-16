"""Прямой доступ к деньгам бизнеса: адреса, балансы, переводы, учёт.

ЧТО ЭТО И ЗАЧЕМ. До сих пор сервис знал только о деньгах, которые идут
мерчантам. Деньги самого бизнеса — оплата пакетов, монеты сети на комиссии —
жили вне системы: их смотрели в блок-обозревателе, а сошлось ли полученное
с ожидаемым, проверяли глазами. Этот модуль закрывает разрыв.

ГРАНИЦА, КОТОРУЮ НЕЛЬЗЯ ПЕРЕХОДИТЬ. Здесь НЕТ отправки средств. Сервис
некастодиальный: ключей от чужих адресов у него нет и не будет, а собственные
средства бизнеса тратить из бота — значит превратить панель наблюдения
в горячий кошелёк с одним паролем от Telegram. Всё, что здесь есть, — чтение
и учёт. Это осознанное ограничение, а не недоделка.

ПОЧЕМУ АДРЕСА ХРАНЯТСЯ. Адрес приёма собственных платежей, кошелёк для газа,
адрес мерчанта при разборе. Строки длинные, их вставляют руками, и однажды
вставят не ту. Память об адресах — это не удобство, а защита от такой ошибки.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, replace
from datetime import datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from invora.i18n import t
from invora.chains.base import (
    NATIVE_CONTRACT,
    AddressBalance,
    Balance,
    ChainError,
    UnsupportedAddress,
)
from invora.core.assets import NATIVE_DECIMALS, NATIVE_SYMBOLS, assets_for_network
from invora.db.models import (
    Invoice,
    LedgerEntry,
    LedgerKind,
    Merchant,
    Wallet,
    WatchedAddress,
    WatchedKind,
    utcnow,
)
from invora.services import billing
from invora.services.admin import AdminError, record_action

logger = logging.getLogger(__name__)

#: Сколько последних блоков (или секунд, или слотов) считать «недавним».
#:
#: Единицы у сетей разные, и перепутать их нельзя: 1200 для Tron — это час,
#: а 1200 для TON — двадцать минут, потому что там единица измерения секунда.
#: Значения подобраны как «примерно час» в каждой сети.
RECENT_WINDOW = {
    "tron": 1_200,       # блоки, ~3 с каждый
    "bsc": 1_200,        # блоки, ~3 с каждый
    "ton": 3_600,        # СЕКУНДЫ мастерчейн-блока
    "solana": 9_000,     # слоты, ~400 мс каждый
}

#: Сколько последних переводов показывать на экране адреса.
RECENT_LIMIT = 8

#: Бюджет времени на чтение одной сети для экранов пульта.
#:
#: Не «сколько нужно сети», а «сколько мы готовы ждать, не отвечая людям»:
#: пока обработчик работает, бот не обслуживает никого. Живая сеть отвечает
#: за доли секунды, поэтому бюджет щедрый, но конечный: 25 секунд владелец
#: переживёт, а «завис навсегда» — нет.
BALANCE_BUDGET_SECONDS = 25.0


@dataclass(frozen=True, slots=True)
class WatchedRow:
    """Адрес в памяти сервиса, вместе с его балансом."""

    id: int
    network: str
    address: str
    label: str
    kind: str
    is_active: bool
    created_at: datetime | None
    balances: list[Balance] | None = None
    error: str | None = None

    @property
    def title(self) -> str:
        return self.label or f"{self.network}: {self.address[:16]}…"


async def normalize_for(network: str, address: str) -> str:
    """Привести адрес к канонической форме для указанной сети.

    Проверка идёт тем же кодом, что и при добавлении кошелька мерчантом:
    отдельная «панельная» проверка рано или поздно разошлась бы с рабочей,
    и в памяти сервиса оказался бы адрес, которого не понимает воркер.
    """
    key = (network or "").strip().lower()
    if key == "tron":
        from invora.chains.tron import normalize_address as tron_normalize

        return tron_normalize(address)
    if key == "bsc":
        from invora.chains.evm import normalize_address as evm_normalize

        return evm_normalize(address)
    if key == "ton":
        from invora.chains.ton import normalize_address as ton_normalize

        return ton_normalize(address)
    if key == "solana":
        from invora.chains.solana import normalize_address as solana_normalize

        return solana_normalize(address)
    raise AdminError(
                t("err.network.unsupported_short", network=repr(network))
            )


async def remember_address(
    session: AsyncSession,
    *,
    network: str,
    address: str,
    label: str,
    kind: WatchedKind,
    admin_id: int,
) -> WatchedAddress:
    """Запомнить адрес. Повторное добавление того же адреса — не ошибка."""
    try:
        normalized = await normalize_for(network, address)
    except UnsupportedAddress as exc:
        raise AdminError(
                    t("err.vault.address_unparsed", reason=exc)
                ) from exc

    existing = await session.scalar(
        select(WatchedAddress).where(
            WatchedAddress.network == network.strip().lower(),
            WatchedAddress.address_norm == normalized,
        )
    )
    if existing is not None:
        # Адрес уже в памяти. Обновляем подпись, если её уточнили: это
        # ожидаемое поведение, а не повод для отказа.
        if label:
            existing.label = label
        existing.is_active = True
        await session.flush()
        return existing

    entry = WatchedAddress(
        network=network.strip().lower(),
        address=address.strip(),
        address_norm=normalized,
        label=label.strip()[:255],
        kind=kind,
    )
    session.add(entry)
    try:
        # Точка сохранения, а не откат всей транзакции: полный откат сделал бы
        # негодными уже загруженные объекты вызывающего, и следующее обращение
        # к ним упало бы вместо понятного «адрес уже добавлен».
        async with session.begin_nested():
            await session.flush()
    except IntegrityError as exc:
        # Гонка двух нажатий: строку успел вставить кто-то другой.
        raise AdminError(t("err.vault.address_exists")) from exc
    await record_action(
        session,
        admin_id=admin_id,
        action="vault.remember",
        target=f"watched:{entry.id}",
        details=f"{network} {normalized[:24]}… ({kind.value})",
    )
    if kind is WatchedKind.OURS:
        # НАШ АДРЕС — ЭТО И ЕСТЬ АДРЕС ПРИЁМА ОПЛАТЫ ЗА ПАКЕТЫ. Раньше адреса
        # приёма задавались ещё и переменной окружения, и это было
        # дублирование: два списка расходятся, а расхождение здесь означает
        # счёт, выставленный на адрес, которого владелец не ждёт. Теперь
        # «Наши адреса» в пульте — единственное место, где они перечислены,
        # и добавление адреса сразу делает его кошельком приёма.
        await billing.ensure_service_wallet(
            session, network=entry.network, address=normalized
        )
    logger.warning("владелец %s запомнил адрес %s в сети %s", admin_id, normalized, network)
    return entry


async def sync_service_wallets(session: AsyncSession) -> int:
    """Привести кошельки приёма в соответствие с «нашими» адресами.

    ЗАЧЕМ ОТДЕЛЬНАЯ СВЕРКА. Адреса в пульте могли быть добавлены РАНЬШЕ, чем
    появилась связь «наш адрес = адрес приёма оплаты за пакеты». Тогда они
    остались бы только наблюдаемыми, и оплата пакета криптой молча пропала бы:
    кнопка исчезла, а причина не видна нигде. Сверка идемпотентна и запускается
    там, где это важно: при открытии тарифа и перед выставлением счёта
    на пакет.

    Возвращает число адресов, по которым кошелёк пришлось завести.
    """
    rows = list(
        (
            await session.execute(
                select(WatchedAddress).where(
                    WatchedAddress.kind == WatchedKind.OURS,
                    WatchedAddress.is_active.is_(True),
                )
            )
        )
        .scalars()
        .all()
    )
    created = 0
    for row in rows:
        try:
            _wallet, was_created = await billing.ensure_service_wallet(
                session, network=row.network, address=row.address_norm
            )
        except Exception as exc:  # noqa: BLE001 — адрес мог устареть, это не поломка
            logger.warning(
                "наш адрес %s в сети %s не стал кошельком приёма: %s",
                row.address_norm[:16],
                row.network,
                exc,
            )
            continue
        created += int(was_created)
    if created:
        logger.warning("кошельков приёма заведено сверкой: %s", created)
    return created


async def forget_address(
    session: AsyncSession, *, address_id: int, admin_id: int
) -> WatchedAddress:
    """Убрать адрес из памяти.

    Строка удаляется, а не помечается неактивной: это память об адресе,
    а не история операций, и мусор в списке мешает ровно так же, как мусор
    в переписке. История действий при этом остаётся в журнале пульта.
    """
    entry = await session.get(WatchedAddress, address_id)
    if entry is None:
        raise AdminError(t("err.vault.address_not_found"))
    await record_action(
        session,
        admin_id=admin_id,
        action="vault.forget",
        target=f"watched:{entry.id}",
        details=f"{entry.network} {entry.address_norm[:24]}…",
    )
    if entry.kind == WatchedKind.OURS.value:
        # Симметрия к добавлению: «убрал наш адрес» означает и «больше не
        # принимаем на него оплату пакетов». Иначе счёт за пакет выставлялся бы
        # на адрес, который владелец только что удалил из памяти.
        await _disable_service_wallet(
            session, network=entry.network, address_norm=entry.address_norm
        )
    await session.delete(entry)
    await session.flush()
    return entry


async def _disable_service_wallet(
    session: AsyncSession, *, network: str, address_norm: str
) -> None:
    """Выключить наш кошелёк приёма: адрес убрали из памяти."""
    service = await billing.service_merchant(session)
    wallet = await session.scalar(
        select(Wallet).where(
            Wallet.merchant_id == service.id,
            Wallet.network == network,
            Wallet.address_norm == address_norm,
        )
    )
    if wallet is None:
        return
    wallet.is_active = False
    await session.flush()
    logger.info("наш кошелёк приёма в сети %s выключен", network)


async def address_by_id(session: AsyncSession, address_id: int) -> WatchedRow | None:
    """Один запомненный адрес по идентификатору.

    Нужен там, где решается, МОЖНО ли зачислять: зачислять в доход бизнеса
    позволено только на наши адреса, а не на адрес мерчанта.
    """
    row = await session.get(WatchedAddress, address_id)
    if row is None:
        return None
    return WatchedRow(
        id=row.id,
        network=row.network,
        address=row.address,
        label=row.label,
        kind=getattr(row.kind, "value", str(row.kind)),
        is_active=row.is_active,
        created_at=row.created_at,
    )


async def list_addresses(
    session: AsyncSession, *, only_ours: bool = False
) -> list[WatchedRow]:
    query = select(WatchedAddress).order_by(WatchedAddress.network, WatchedAddress.id)
    if only_ours:
        query = query.where(WatchedAddress.kind == WatchedKind.OURS)
    rows = (await session.execute(query)).scalars()
    return [
        WatchedRow(
            id=row.id,
            network=row.network,
            address=row.address,
            label=row.label,
            kind=getattr(row.kind, "value", str(row.kind)),
            is_active=row.is_active,
            created_at=row.created_at,
        )
        for row in rows
    ]


async def read_balances(settings, rows: list[WatchedRow]) -> list[WatchedRow]:  # noqa: ANN001
    """Прочитать балансы всех запомненных адресов с живых сетей.

    Живой запрос, а не кэш: смысл экрана — показать, что на адресах СЕЙЧАС.
    Если сеть недоступна, её адреса получают ошибку, а остальные всё равно
    показываются: недоступность одного провайдера не должна скрывать балансы
    в других сетях.

    СЕТИ ЧИТАЮТСЯ ОДНОВРЕМЕННО И С БЮДЖЕТОМ ВРЕМЕНИ. Так было не всегда,
    и это исправление по живому случаю. Раньше сети опрашивались по очереди
    и без ограничения: четыре сети складывались в сумму задержек, а один
    медленный провайдер держал обработчик сколько угодно. Пока обработчик
    работает, бот не отвечает НИКОМУ — апдейты обрабатываются по очереди, —
    и владелец видел «бот завис» вместо экрана. Теперь худший случай
    ограничен `BALANCE_BUDGET_SECONDS`, и в этом случае в строке адреса
    честно написано, что сеть не ответила.
    """
    from invora.workers.main import build_adapters

    if not rows:
        return rows
    try:
        adapters = {adapter.network: adapter for adapter in build_adapters(settings)}
    except Exception as exc:  # noqa: BLE001 — неверная конфигурация сетей
        logger.error("адаптеры сетей не собрались: %s", exc)
        return [
            replace(
                row, error=t("adm.vault.adapters_failed", reason=exc)
            )
            for row in rows
        ]

    by_network: dict[str, list[WatchedRow]] = {}
    for row in rows:
        by_network.setdefault(row.network, []).append(row)

    async def read_network(
        network: str, group: list[WatchedRow]
    ) -> list[WatchedRow]:
        adapter = adapters.get(network)
        if adapter is None:
            return [_with_error(row, "сеть не включена в конфигурации") for row in group]
        tokens = [
            (asset.contract, asset.symbol, asset.decimals)
            for asset in assets_for_network(network)
        ]
        addresses = {row.address for row in group}
        try:
            balances = await asyncio.wait_for(
                adapter.balances(addresses, tokens), timeout=BALANCE_BUDGET_SECONDS
            )
        except TimeoutError:
            # Отдельный текст: «сеть не ответила вовремя» — это не то же самое,
            # что «сеть вернула ошибку», и чинится иначе (провайдер, квота, сеть).
            return [
                _with_error(
                    row, f"сеть не ответила за {BALANCE_BUDGET_SECONDS:.0f} с"
                )
                for row in group
            ]
        except Exception as exc:  # noqa: BLE001 — сеть недоступна, это и показываем
            return [_with_error(row, f"{type(exc).__name__}: {exc}") for row in group]

        index = {item.address: item for item in balances}
        result: list[WatchedRow] = []
        for row in group:
            balance: AddressBalance | None = index.get(row.address)
            if balance is None:
                # Адрес не совпал по канонической форме: адаптер вернул свою.
                balance = next(
                    (item for item in balances if item.address == row.address), None
                )
            if balance is None:
                result.append(_with_error(row, "адрес не вернулся в ответе сети"))
            else:
                result.append(
                    replace(row, balances=balance.balances, error=balance.error)
                )
        return result

    groups = await asyncio.gather(
        *(read_network(network, group) for network, group in by_network.items())
    )
    results: dict[int, WatchedRow] = {}
    for group in groups:
        for row in group:
            results[row.id] = row
    return [results.get(row.id, row) for row in rows]


def _with_error(row: WatchedRow, error: str) -> WatchedRow:
    return replace(row, error=error)


async def read_recent_transfers(
    settings, row: WatchedRow, *, limit: int = RECENT_LIMIT  # noqa: ANN001
) -> tuple[list, str | None]:
    """Переводы на запомненный адрес за последний час.

    Окно задаётся в единицах сети (см. `RECENT_WINDOW`). Читается тем же
    методом, которым пользуются воркеры: отдельная «панельная» реализация
    разошлась бы с рабочей, и пульт показывал бы одно, а матчер видел другое.
    """
    from invora.workers.main import build_adapters

    try:
        adapters = {adapter.network: adapter for adapter in build_adapters(settings)}
    except Exception as exc:  # noqa: BLE001
        return [], f"сети не собрались: {exc}"
    adapter = adapters.get(row.network)
    if adapter is None:
        return [], "сеть не включена в конфигурации"

    window = RECENT_WINDOW.get(row.network, 1_000)
    # Тот же бюджет, что у экрана со списком: обработчик не имеет права
    # держать бота дольше (см. BALANCE_BUDGET_SECONDS).
    try:
        latest = await asyncio.wait_for(
            adapter.latest_block(), timeout=BALANCE_BUDGET_SECONDS
        )
    except TimeoutError:
        return [], f"вершина цепи не получена за {BALANCE_BUDGET_SECONDS:.0f} с"
    except ChainError as exc:
        return [], f"вершина цепи не получена: {exc}"
    try:
        result = await asyncio.wait_for(
            adapter.transfers_in_range(
                max(0, latest - window), latest, {row.address}
            ),
            timeout=BALANCE_BUDGET_SECONDS,
        )
    except TimeoutError:
        return [], f"переводы не прочитаны за {BALANCE_BUDGET_SECONDS:.0f} с"
    except Exception as exc:  # noqa: BLE001
        return [], f"{type(exc).__name__}: {exc}"
    events = sorted(result.events, key=lambda item: item.block_number, reverse=True)
    if result.error:
        return events[:limit], result.error
    return events[:limit], None


async def credit_transfer(
    session: AsyncSession,
    *,
    event,  # noqa: ANN001 — TransferEvent
    label: str,
    admin_id: int,
) -> LedgerEntry:
    """Засчитать пришедший перевод в доход бизнеса.

    Учёт ведётся В ТОЙ МОНЕТЕ, в которой пришли деньги, а не в рублях:
    пересчёт по курсу потребовал бы источника курса и решения о моменте
    пересчёта, а это уже бухгалтерия, а не панель. Сказать «пришло 500 USDT»
    честнее, чем показать рублёвую сумму, посчитанную неизвестно когда.

    Повторное зачисление одного и того же перевода не создаёт вторую запись:
    ключ идемпотентности — пара (хеш транзакции, индекс лога).
    """
    reference = f"{event.tx_hash}:{event.log_index}"
    symbol, decimals = asset_of(event.contract, event.network)
    # Быстрая проверка ради понятного сообщения; настоящую защиту от повтора
    # держит уникальный индекс по external_ref: две одновременные попытки
    # прошли бы эту проверку обе и удвоили доход.
    existing = await session.scalar(
        select(LedgerEntry.id).where(LedgerEntry.external_ref == reference)
    )
    if existing is not None:
        raise AdminError(t("err.vault.transfer_credited"))

    entry = LedgerEntry(
        # Деньги бизнеса: мерчанта у них нет. Именно ради этого случая
        # колонка стала необязательной — иначе записать доход было некуда.
        merchant_id=None,
        kind=LedgerKind.TOPUP,
        amount_minor=event.amount_raw,
        currency=symbol,
        decimals=decimals,
        external_ref=reference,
        description=t(
            "ledger.transfer",
            network=label or event.network,
            reference=reference,
        ),
    )
    session.add(entry)
    try:
        # Точка сохранения: полный откат сделал бы негодными уже загруженные
        # объекты вызывающего, и следующее обращение к ним упало бы вместо
        # понятного «перевод уже зачислен».
        async with session.begin_nested():
            await session.flush()
    except IntegrityError as exc:
        # Гонка: строку успел вставить кто-то другой.
        raise AdminError(t("err.vault.transfer_credited")) from exc
    await record_action(
        session,
        admin_id=admin_id,
        action="vault.credit",
        target=f"ledger:{entry.id}",
        details=f"{event.amount_raw} {entry.currency} ({reference[:24]}…)",
    )
    return entry


#: Сети, для которых у нас есть реестр активов.
NETWORKS = ("tron", "bsc", "ton", "solana")


def asset_of(contract: str, network: str = "") -> tuple[str, int]:
    """Символ и знаковость актива: `(symbol, decimals)`.

    Знаковость нужна не для красоты, а потому что без неё сумма нечитаема.
    У USDT в Tron шесть знаков, у USDT в BSC — восемнадцать: одно и то же
    число 5000000 означает 5 USDT в первом случае и 0.000000000005 во втором.
    Символа для счёта мало — вот почему знаковость хранится в записи учёта.
    """
    if not contract or contract == NATIVE_CONTRACT:
        return (
            NATIVE_SYMBOLS.get(network, "NATIVE"),
            NATIVE_DECIMALS.get(network, 0),
        )
    for candidate in NETWORKS:
        for asset in assets_for_network(candidate):
            if asset.contract == contract:
                return asset.symbol, asset.decimals
    # Неизвестный контракт нельзя выдавать за известный актив: ошибка
    # в названии монеты — это ошибка в учёте.
    return "UNKNOWN", 0


def symbol_of(contract: str, network: str = "") -> str:
    """Символ актива по контракту. Короткая форма `asset_of` для экранов."""
    return asset_of(contract, network)[0]


async def business_balance(session: AsyncSession) -> list[tuple[str, int, int]]:
    """Сколько доходов бизнеса записано в учёте: `(монета, знаков, сумма)`.

    Считается по движениям, а не хранится отдельным полем: одно место правды
    надёжнее кэша, который может разойтись с журналом.

    Группировка идёт по паре «монета + знаковость», а не по одному названию.
    Причина в том, что USDT бывает шестизначный (Tron) и восемнадцатизначный
    (BSC): сложив их под одним названием, мы получили бы число, у которого
    нет смысла, — и показали бы его как баланс.
    """
    rows = (
        await session.execute(
            select(
                LedgerEntry.currency,
                LedgerEntry.decimals,
                func.sum(LedgerEntry.amount_minor),
            )
            # Деньги бизнеса — записи без мерчанта: у мерчантских движений
            # свой баланс, и складывать их в один итог нельзя.
            .where(LedgerEntry.merchant_id.is_(None))
            .group_by(LedgerEntry.currency, LedgerEntry.decimals)
            .order_by(func.sum(LedgerEntry.amount_minor).desc())
        )
    ).all()
    return [(currency, int(decimals or 0), int(total or 0)) for currency, decimals, total in rows]


async def merchant_addresses(session: AsyncSession) -> list[WatchedRow]:
    """Адреса кошельков мерчантов — для быстрого добавления в память.

    Не копии: показываем то, что уже есть в базе, чтобы владелец сервиса
    не вставлял адрес руками и не ошибся в нём.
    """
    rows = (
        await session.execute(
            select(Wallet, Merchant)
            .join(Merchant, Merchant.id == Wallet.merchant_id)
            .order_by(Wallet.id)
        )
    ).all()
    return [
        WatchedRow(
            id=wallet.id,
            network=wallet.network,
            address=wallet.address,
            label=f"{merchant.title or merchant.telegram_id} · {wallet.asset}",
            kind=WatchedKind.MERCHANT.value,
            is_active=wallet.is_active,
            created_at=wallet.created_at if hasattr(wallet, "created_at") else None,
        )
        for wallet, merchant in rows
    ]
