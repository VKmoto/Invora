"""Курсор сканирования блокчейна.

Без сохранённого курсора рестарт воркера либо теряет блоки (пропущенные
платежи), либо пересканирует всю историю. Оба варианта неприемлемы, поэтому
курсор — обязательная часть схемы, а не оптимизация.
"""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from invora.db.models import ChainCursor


async def get_or_init_cursor(
    session: AsyncSession,
    network: str,
    latest_block: int,
    *,
    start_lag: int = 1,
) -> ChainCursor:
    """Взять курсор или завести его на `latest_block - start_lag`.

    Новый курсор намеренно ставится у вершины цепи, а не на нуле: сканировать
    Tron с блока 0 — это десятки миллионов блоков и недели работы ради
    платежей, которых всё равно не было до нашего запуска.
    """
    cursor = await session.get(ChainCursor, network)
    if cursor is None:
        cursor = ChainCursor(
            network=network,
            last_scanned_block=max(0, latest_block - max(0, start_lag)),
        )
        session.add(cursor)
        await session.flush()
    return cursor


def next_range(cursor_block: int, latest_block: int, *, safe_lag: int, max_blocks: int) -> tuple[int, int]:
    """Диапазон блоков для следующего прохода.

    `safe_lag` защищает от чтения самого свежего блока: он ещё может быть
    заменён, и подтверждать по нему нечего.

    Возвращает (from_block, to_block); если сканировать нечего, to_block < from_block.
    """
    from_block = cursor_block + 1
    head = latest_block - max(0, safe_lag)
    to_block = min(head, cursor_block + max(1, max_blocks))
    return from_block, to_block
