"""comment on unmatched transfers

Revision ID: 9c4f1a7b2e35
Revises: 2f912a344e0e
Create Date: 2026-10-14 16:20:00.000000
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "9c4f1a7b2e35"
down_revision: str | None = "2f912a344e0e"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Комментарий к переводу в очереди ручной привязки.

    Зачем: плательщик в TON и Solana может приложить к переводу текст, и часто
    там номер заказа. Если автоматика платёж не сопоставила, мерчанту нужна
    эта подсказка — иначе он видит только сумму и адрес и вынужден угадывать,
    к какому заказу отнести деньги.

    Колонка необязательная: в Tron и EVM комментария у перевода токена нет
    вовсе, поэтому пустое значение здесь — норма, а не недосмотр.
    """
    op.add_column(
        "unmatched_transfers",
        sa.Column("comment", sa.String(length=256), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("unmatched_transfers", "comment")
