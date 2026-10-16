"""invoice source

Revision ID: b7c2e15d4a90
Revises: a1d3c70b95e2
Create Date: 2026-10-16 13:40:00.000000
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "b7c2e15d4a90"
down_revision: str | None = "a1d3c70b95e2"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Источник счёта: API, меню мерчанта, тестовый платёж или оплата пакета.

    Зачем. Ручные счета из меню ограничены по числу, и считать их нужно
    надёжно. Догадка по ключу идемпотентности работала бы, но это совпадение
    строк, а не свойство счёта: любой счёт из API с похожим ключом попал бы
    в тот же счётчик. Поле же заодно отвечает на вопрос «пользуются ли
    интеграцией или щёлкают кнопки» — для сервиса, который API и продаёт,
    это разные вещи.

    Колонка необязательная: у счетов, созданных до этого момента, источника
    нет, и пустое значение здесь честнее, чем приписанный API. Значения
    короткие и перечислены в модели (`api`, `bot`, `bot_test`, `topup`).
    """
    op.add_column(
        "invoices",
        sa.Column("source", sa.String(length=16), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("invoices", "source")
