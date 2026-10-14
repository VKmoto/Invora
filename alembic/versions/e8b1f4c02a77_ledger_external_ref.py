"""ledger external ref

Revision ID: e8b1f4c02a77
Revises: c4a7d2e91f60
Create Date: 2026-10-14 21:10:00.000000
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "e8b1f4c02a77"
down_revision: str | None = "c4a7d2e91f60"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Внешняя ссылка движения и уникальность по ней.

    Зачем: зачисление дохода бизнеса опознавало повтор поиском по тексту
    описания. Это работало, но не защищало от гонки: две одновременные
    попытки зачислить один перевод прошли бы проверку обе и создали две
    записи — то есть удвоили доход. Теперь повтор ловит уникальный индекс.

    Индекс частичный: у движений мерчантов внешней ссылки нет, и пустые
    значения не должны мешать друг другу.
    """
    op.add_column(
        "ledger_entries", sa.Column("external_ref", sa.String(length=160), nullable=True)
    )
    op.create_index(
        "uq_ledger_external_ref",
        "ledger_entries",
        ["external_ref"],
        unique=True,
        postgresql_where=sa.text("external_ref IS NOT NULL"),
        sqlite_where=sa.text("external_ref IS NOT NULL"),
    )


def downgrade() -> None:
    op.drop_index("uq_ledger_external_ref", table_name="ledger_entries")
    op.drop_column("ledger_entries", "external_ref")
