"""Поля заявки мерчанта.

ЗАЧЕМ. Модерация без заявки — решение наугад: владелец видит номер и название
и не знает, что за поток ему предлагают обслуживать. Четыре поля закрывают
этот пробел: что продаётся, ссылка на бота/сайт, описание потока и время
отправки.

ПОЧЕМУ ВСЕ NULLABLE. У мерчантов, созданных до правила, заявок нет. Требовать
её задним числом значит остановить работу тех, кто уже платит, — а правило
вводится для новых.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision: str = "e1c4f2b93d57"
down_revision: str | None = "c3f8a1d6b204"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    op.add_column("merchants", sa.Column("application_what", sa.String(500), nullable=True))
    op.add_column("merchants", sa.Column("application_link", sa.String(300), nullable=True))
    op.add_column("merchants", sa.Column("application_flow", sa.Text(), nullable=True))
    op.add_column(
        "merchants",
        sa.Column("application_at", sa.DateTime(timezone=True), nullable=True),
    )


def downgrade() -> None:
    for name in (
        "application_at",
        "application_flow",
        "application_link",
        "application_what",
    ):
        op.drop_column("merchants", name)
