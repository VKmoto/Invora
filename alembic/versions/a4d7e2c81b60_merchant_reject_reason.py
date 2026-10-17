"""Причина отказа по заявке мерчанта.

ЗАЧЕМ. Отказ — не разовое сообщение в чате: человек правит заявку, глядя
именно на причину. Сообщение пролистывается и теряется, а через день никто
не помнит, что было не так. Поэтому причина живёт на мерчанте до следующего
решения.

ПОЧЕМУ ОДНА КОЛОНКА, А НЕ СТАТУС. Само состояние «отклонён» — это значение
`merchants.status` (`rejected`), оно хранится строкой и миграции не требует.
А причина — это текст, которого в схеме не было вовсе.

ПОЧЕМУ NULLABLE. У всех существующих мерчантов отказа не было. Пустое
значение — законное состояние: «причины нет, потому что и отказа не было».
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision: str = "a4d7e2c81b60"
down_revision: str | None = "e1c4f2b93d57"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    op.add_column(
        "merchants",
        sa.Column("application_reject_reason", sa.Text(), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("merchants", "application_reject_reason")
