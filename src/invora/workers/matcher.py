"""Воркер-матчер: сопоставляет входящие переводы с инвойсами.

Работает с любым адаптером сети через `transfers_in_range`. Разница между
Tron и EVM остаётся внутри адаптеров: Tron читает блоки по одному, EVM делает
один `eth_getLogs` на диапазон. Матчер об этом не знает.

Курсор двигается только до блока, который адаптер подтвердил как прочитанный
(`RangeResult.last_block`). Если провайдер ответил ошибкой на середине
диапазона, проход останавливается: лучше задержаться, чем пропустить блок
с платежом — пропущенное не восстановить.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from invora.chains.base import ChainAdapter
from invora.core.assets import UnknownAsset, get_asset, is_verified
from invora.db.models import (
    ACTIVE_INVOICE_STATUSES,
    ChainCursor,
    Invoice,
    Wallet,
)
from invora.services.alerts import alert_owners_from_env
from invora.services.matching import (
    MatchKind,
    record_native_transfer,
    record_transfer,
)
from invora.workers.cursor import get_or_init_cursor, next_range

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class WalletBinding:
    """Кошелёк и контракт, который для него считается настоящим."""

    wallet: Wallet
    contract: str


@dataclass
class ScanResult:
    network: str = ""
    from_block: int | None = None
    to_block: int | None = None
    scanned_blocks: int = 0
    transfers_seen: int = 0
    matched: int = 0
    unmatched: int = 0
    duplicates: int = 0
    rejected: int = 0
    stopped_early: bool = False
    cursor: int = 0
    error: str | None = None
    #: Сколько блоков осталось до вершины после этого прохода.
    #:
    #: Нужно, чтобы решить, спать ли перед следующим: пока разрыв большой,
    #: пауза только удлиняет отставание.
    lag_remaining: int = 0

    @property
    def did_work(self) -> bool:
        return self.scanned_blocks > 0

    @property
    def catching_up(self) -> bool:
        """Проход шёл в режиме догона."""
        return self.catch_up

    #: Признак того, что батч был увеличен ради догона.
    catch_up: bool = False


async def load_bindings(session: AsyncSession, network: str) -> dict[str, WalletBinding]:
    """Карта «нормализованный адрес → кошелёк и ожидаемый контракт».

    Кошельки с незарегистрированным или непроверенным активом пропускаются:
    принять фейковый токен за настоящий хуже, чем не принять ничего.
    """
    result = await session.execute(
        select(Wallet).where(Wallet.network == network, Wallet.is_active.is_(True))
    )
    bindings: dict[str, WalletBinding] = {}
    for wallet in result.scalars():
        try:
            asset = get_asset(wallet.network, wallet.asset)
        except UnknownAsset:
            logger.warning("кошелёк %s: актив %s не в реестре, пропущен", wallet.id, wallet.asset)
            continue
        if not is_verified(asset):
            logger.warning(
                "кошелёк %s: контракт актива %s не подтверждён, пропущен",
                wallet.id,
                asset.key,
            )
            continue
        bindings[wallet.address_norm] = WalletBinding(wallet=wallet, contract=asset.contract)
    return bindings


class ChainMatcher:
    def __init__(
        self,
        *,
        session_factory: async_sessionmaker[AsyncSession],
        client: ChainAdapter,
        network: str | None = None,
        safe_lag: int = 1,
        start_lag: int = 1,
        max_blocks_per_pass: int = 50,
        cheap_blocks_per_pass: int | None = None,
        lag_warn_blocks: int = 200,
        catch_up_blocks: int = 500,
        max_lookback_blocks: int = 0,
    ) -> None:
        self._session_factory = session_factory
        self._client = client
        # Адаптер знает свою сеть — дублировать её в конфигурации воркера незачем.
        self._network = network or client.network
        self._safe_lag = safe_lag
        self._start_lag = start_lag
        self._max_blocks_per_pass = max_blocks_per_pass
        #: Потолок чтения для ДЕШЁВОГО режима: когда адаптер читает не блок
        #: за блоком, а одним запросом на адрес (так умеет Tron через
        #: TronGrid v1), размер диапазона почти не влияет на число запросов.
        #: Без этого Tron полз по 50 блоков за проход, хотя мог бы 2000:
        #: в обычной жизни это незаметно (цепь даёт 10 блоков за проход),
        #: но после перезапуска разрыв в тысячи блоков закрывался десятками
        #: минут вместо секунд.
        self._cheap_blocks_per_pass = cheap_blocks_per_pass
        self._lag_warn_blocks = max(1, lag_warn_blocks)
        #: Потолок чтения при догоне. Больше обычного батча, потому что
        #: пауза между проходами фиксированная: пока разрыв большой, выгоднее
        #: прочитать больше за один проход, чем много раз простаивать.
        self._catch_up_blocks = max(max_blocks_per_pass, catch_up_blocks)
        #: Предел, дальше которого курсор не догоняют, а подтягивают к вершине.
        #: Ноль отключает: тогда поведение прежнее, догон любой ценой.
        self._max_lookback_blocks = max(0, max_lookback_blocks)

    def _batch_size(self, catch_up: bool) -> int:
        """Сколько блоков читать за этот проход.

        Обычный потолок — из настроек (50 для Tron). Догон читает больше, потому
        что пауза между проходами фиксированная и простаивать дороже. А если
        адаптер читает ДЕШЁВО — одним запросом на адрес, а не блок за блоком, —
        диапазон можно взять ещё шире: у Tron число запросов от размера
        диапазона почти не зависит.

        Как адаптер читает, решает он сам: `scan_mode` есть только у Tron,
        и он честно говорит `address` или `block`. У остальных сетей атрибута
        нет, и они получают обычный потолок.
        """
        size = self._catch_up_blocks if catch_up else self._max_blocks_per_pass
        if self._cheap_blocks_per_pass and getattr(self._client, "scan_mode", None) == "address":
            size = max(size, self._cheap_blocks_per_pass)
        return size

    async def _warn_about_unpaid_invoices(self, session: AsyncSession) -> None:
        """Сказать вслух, если после подтягивания курсора остались неоплаченные счета.

        Пропуск блока — это платёж, которого мы не увидим. По истёкшим счетам
        это не потеря: их всё равно нельзя оплатить. Но если в базе висит
        неоплаченный счёт, платёж по нему мог попасть в пропущенное окно,
        и мерчант будет ждать денег, которые уже пришли. Молчать об этом
        нельзя — это ровно тот случай, когда «всё работает» и «деньги
        потерялись» выглядят одинаково.
        """
        row = (
            await session.execute(
                select(func.count(Invoice.id), func.min(Invoice.created_at)).where(
                    Invoice.status.in_(ACTIVE_INVOICE_STATUSES)
                )
            )
        ).one()
        count, oldest = row
        if count:
            logger.warning(
                "%s: после подтягивания курсора в базе %s неоплаченных счетов, "
                "самый старый от %s. Если платёж по ним пришёл в пропущенном окне, "
                "матчер его не найдёт — проверьте поступления вручную "
                "(раздел «Переводы» в админ-панели).",
                self._network,
                count,
                oldest,
            )

    async def scan_once(self) -> ScanResult:
        """Один проход: прочитать цепь и записать найденное.

        Транзакции к базе намеренно короткие, и внутри них **нет сетевых
        вызовов к цепи**. Иначе получается так: транзакция открыта, пока
        воркер читает блоки (секунды, а на медленном канале — десятки секунд),
        и всё это время соединение простаивает. Управляемая база за пулером
        такое соединение закрывает, и проход падает с «connection is closed»
        уже посреди работы. Проверено на живой цепи: ошибка воспроизвелась
        дважды, причём один раз — уже после того, как матчер нашёл платёж.

        Побочная польза не меньше: длинная транзакция держит снимок и мешает
        очистке в PostgreSQL. Короткие транзакции здесь — не оптимизация,
        а условие работоспособности.
        """
        result = ScanResult(network=self._network)

        # 1. Привязки. Короткая транзакция, сеть не участвует.
        async with self._session_factory() as session:
            bindings = await load_bindings(session, self._network)
        if not bindings:
            logger.info(
                "нет активных кошельков для %s — сканировать нечего", self._network
            )
            return result

        # 2. Вершина цепи. Соединение с базой не удерживается.
        latest = await self._client.latest_block()

        # 3. Курсор и диапазон. Курсор сохраняется всегда — иначе он
        # создавался бы заново в каждом проходе и всегда вставал бы на границу
        # подтверждений, то есть сканирование не началось бы никогда.
        async with self._session_factory() as session:
            cursor = await get_or_init_cursor(
                session, self._network, latest, start_lag=self._start_lag
            )
            cursor_block = cursor.last_scanned_block
            lag_now = latest - cursor_block
            # Курсор мог отстать настолько, что догонять его бессмысленно.
            # Инвойс живёт минуты, а догон идёт фиксированными порциями:
            # разрыв в миллионы единиц закрывается сутками, и всё это время
            # платежи находятся с задержкой в эти же сутки. Платёж по счёту,
            # истёкшему месяцы назад, всё равно не будет зачтён, поэтому
            # сканировать этот период — чистая потеря времени.
            #
            # Молча пропускать нельзя: пропуск — это блоки, которых мы
            # не прочитали. Поэтому предупреждение с точным числом.
            if (
                self._max_lookback_blocks
                and lag_now > self._max_lookback_blocks
            ):
                new_block = latest - self._safe_lag - self._max_lookback_blocks
                skipped = new_block - cursor_block
                logger.warning(
                    "%s: курсор отстал на %s единиц — это больше предела %s. "
                    "Подтягиваю его к вершине: пропущено %s единиц (курсор %s → %s, "
                    "вершина %s). Счета живут минуты, платёж по давно истёкшему "
                    "счёту всё равно не зачтётся, а догон такого разрыва занял бы "
                    "сутки и всё это время задерживал бы свежие платежи.",
                    self._network,
                    lag_now,
                    self._max_lookback_blocks,
                    skipped,
                    cursor_block,
                    new_block,
                    latest,
                )
                cursor.last_scanned_block = new_block
                cursor_block = new_block
                lag_now = latest - cursor_block
                await self._warn_about_unpaid_invoices(session)
                # Тревога владельцу: в журнал об этом пишется, но журнал
                # читают не всегда, а событие дорогое — часть истории цепи
                # пропущена, и узнать об этом от клиента хуже, чем от бота.
                # Ключ описывает событие (докуда подтянули курсор), поэтому
                # повторные проходы не повторяют тревогу.
                await alert_owners_from_env(
                    session,
                    key="alert.owner.cursor_jump",
                    values={
                        "network": self._network,
                        "skipped": skipped,
                        "from_block": cursor_block,
                        "to_block": new_block,
                    },
                    dedup_key=f"cursor-jump:{self._network}:{new_block}",
                )
            # Догон: пока разрыв больше порога предупреждения, читаем
            # увеличенным батчем. Порог выбран не случайно — это тот же
            # момент, когда о разрыве стоит кричать; значит, и ускорять
            # чтение надо ровно с него.
            catch_up = lag_now > self._lag_warn_blocks
            # Тревога — не на разрыв как таковой, а на ТЯЖЁЛОЕ отставание.
            if lag_now > self._lag_warn_blocks * 10:
                await alert_owners_from_env(
                    session,
                    key="alert.owner.lag",
                    values={
                        "network": self._network,
                        "lag": lag_now,
                        "cursor": cursor_block,
                        "head": latest,
                    },
                    dedup_key=f"lag:{self._network}:{cursor_block // 100_000}",
                )
            batch = self._batch_size(catch_up)
            from_block, to_block = next_range(
                cursor_block,
                latest,
                safe_lag=self._safe_lag,
                max_blocks=batch,
            )
            await session.commit()

        result.from_block = from_block
        result.catch_up = catch_up
        result.cursor = cursor_block

        # Отставание от вершины. Молчать об этом нельзя: если чтение цепи
        # медленнее, чем она растёт, разрыв увеличивается, и платежи
        # не находятся вообще — при этом воркер выглядит работающим.
        # Проверено на живой сети: перевод пролежал ненайденным 9 минут,
        # потому что последовательное чтение блоков не успевало за цепью.
        lag = latest - cursor_block
        if lag > self._lag_warn_blocks:
            logger.warning(
                "%s: матчер отстаёт от вершины на %s блоков (курсор %s, вершина %s). "
                "Если разрыв растёт, платежи не будут находиться: чтение цепи "
                "идёт медленнее, чем она растёт. Проверьте параллельность чтения "
                "блоков и потолок блоков за проход.",
                self._network,
                lag,
                cursor_block,
                latest,
            )

        if to_block < from_block:
            return result

        # 4. Чтение цепи. База не участвует вовсе.
        outcome = await self._client.transfers_in_range(
            from_block, to_block, set(bindings)
        )
        result.stopped_early = not outcome.complete
        result.error = outcome.error
        result.to_block = outcome.last_block
        result.transfers_seen = len(outcome.events)
        if outcome.last_block >= from_block:
            result.scanned_blocks = outcome.last_block - from_block + 1

        # 5. Запись найденного. Снова короткая транзакция.
        async with self._session_factory() as session:
            for event in outcome.events:
                binding = bindings.get(event.to_address)
                if binding is None:
                    continue  # перевод не на наш адрес
                match = await record_transfer(
                    session,
                    wallet=binding.wallet,
                    event=event,
                    expected_contract=binding.contract,
                )
                if match.kind is MatchKind.MATCHED:
                    result.matched += 1
                    logger.info(
                        "платёж найден: инвойс %s, %s raw, tx %s",
                        match.invoice_id,
                        event.amount_raw,
                        event.tx_hash,
                    )
                elif match.kind is MatchKind.UNMATCHED:
                    result.unmatched += 1
                    logger.warning("несопоставленный перевод: %s", match.reason)
                elif match.kind is MatchKind.DUPLICATE:
                    result.duplicates += 1
                else:
                    result.rejected += 1

            # 5б. Нативные переводы (монеты сети). Зачислить их нельзя, но
            # молчать нельзя тем более: плательщик может отправить TRX вместо
            # USDT — на живом платеже так и произошло, и сервис не сказал
            # об этом ничего. Способность необязательная по форме вызова
            # (getattr), но есть она у всех четырёх адаптеров, и это
            # проверяется тестом: сеть без неё — это снова молчание.
            native_reader = getattr(self._client, "native_transfers_in_range", None)
            if native_reader is not None:
                for event in await native_reader(
                    from_block, outcome.last_block, set(bindings)
                ):
                    binding = bindings.get(event.to_address)
                    if binding is None:
                        continue
                    native_match = await record_native_transfer(
                        session, wallet=binding.wallet, event=event
                    )
                    if native_match.kind is MatchKind.UNMATCHED:
                        result.unmatched += 1
                        logger.warning(
                            "нативный перевод на адрес приёма: %s",
                            native_match.reason,
                        )
                    elif native_match.kind is MatchKind.DUPLICATE:
                        result.duplicates += 1

            if outcome.last_block >= from_block:
                stored = await session.get(ChainCursor, self._network)
                if stored is not None:
                    stored.last_scanned_block = outcome.last_block
                result.cursor = outcome.last_block
            await session.commit()

        if not outcome.complete:
            logger.warning(
                "%s: диапазон прочитан не полностью (%s), курсор на %s",
                self._network,
                outcome.error,
                result.cursor,
            )
        # Сколько осталось до вершины: по этому числу воркер решает, спать ли
        # перед следующим проходом. Пока разрыв большой, пауза только удлиняет
        # отставание — а платёж, лежащий в непрочитанных блоках, не найден.
        result.lag_remaining = max(0, latest - result.cursor)
        return result
