"""merchant language

Revision ID: c3f8a1d6b204
Revises: b7c2e15d4a90
Create Date: 2026-10-16 20:05:00.000000
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "c3f8a1d6b204"
down_revision: str | None = "b7c2e15d4a90"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Язык интерфейса мерчанта: `ru` или `en`.

    Зачем в базе, а не только в апдейте. Часть сообщений мерчанту отправляют
    воркеры: уведомления о платежах рождаются в фоновом цикле, где нет апдейта
    Telegram и неоткуда взять язык клиента. Бот запоминает язык при первом же
    обращении, а воркер читает его из этой колонки.

    Колонка необязательная, и это осознанно: у мерчантов, которые уже есть,
    языка нет, и он появится при следующем обращении к боту. Пустое значение
    означает «неизвестен», а не «русский»: по догадке русский показывать
    нельзя, поэтому для пустого значения используется английский.
    """
    op.add_column(
        "merchants",
        sa.Column("language", sa.String(length=8), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("merchants", "language")
