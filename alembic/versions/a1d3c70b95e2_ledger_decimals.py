"""ledger decimals and watched kind as text

Revision ID: a1d3c70b95e2
Revises: e8b1f4c02a77
Create Date: 2026-10-14 22:35:00.000000
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "a1d3c70b95e2"
down_revision: str | None = "e8b1f4c02a77"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Знаковость суммы в учёте и приведение вида адреса к остальной схеме.

    ПЕРВОЕ. `ledger_entries.decimals` — сколько знаков после запятой у монеты.
    Без него сумма нечитаема: у USDT в Tron шесть знаков, у USDT в BSC —
    восемнадцать, и «5000000» означает 5 USDT в одном случае и
    0.000000000005 в другом. Итог по одному названию складывал бы такие числа
    и показывал результат как баланс — то есть выдавал бы бессмыслицу
    за деньги. Восстановить знаковость задним числом нельзя: контракт
    в записи не сохранён.

    ВТОРОЕ. Колонка `watched_addresses.kind` была создана НАТИВНЫМ типом
    PostgreSQL, тогда как вся остальная схема (и модель) хранит перечисления
    строками с проверкой. Значения совпадали, и запись работала, но схема
    разошлась с моделью: автосравнение предложило бы сменить тип на живой
    таблице. Приводим к общему виду.
    """
    op.add_column(
        "ledger_entries",
        sa.Column(
            "decimals", sa.Integer(), nullable=False, server_default=sa.text("0")
        ),
    )

    if op.get_bind().dialect.name != "sqlite":
        # SQLite перечисления нативными не делает вовсе, и там приводить нечего.
        op.execute(
            "ALTER TABLE watched_addresses "
            "ALTER COLUMN kind TYPE varchar(32) USING kind::text"
        )
        op.execute("DROP TYPE IF EXISTS watched_kind")
        op.create_check_constraint(
            "watched_kind",
            "watched_addresses",
            "kind IN ('ours', 'merchant', 'other')",
        )


def downgrade() -> None:
    """Возврат к прежнему виду. Знаковость при откате теряется.

    Это осознанно: колонка `decimals` без данных бесполезна, а сохранить её
    в прежней схеме некуда. Откат на этой ревизии означает «доход бизнеса
    снова нечитаем» — и лучше знать это прямо.
    """
    if op.get_bind().dialect.name != "sqlite":
        op.drop_constraint("watched_kind", "watched_addresses", type_="check")
        op.execute(
            "CREATE TYPE watched_kind AS ENUM ('ours', 'merchant', 'other')"
        )
        op.execute(
            "ALTER TABLE watched_addresses "
            "ALTER COLUMN kind TYPE watched_kind USING kind::watched_kind"
        )
    op.drop_column("ledger_entries", "decimals")
