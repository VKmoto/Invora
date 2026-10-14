"""watched addresses

Revision ID: c4a7d2e91f60
Revises: 9c4f1a7b2e35
Create Date: 2026-10-14 19:40:00.000000
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "c4a7d2e91f60"
down_revision: str | None = "9c4f1a7b2e35"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

#: Значения перечисления. Задаются явно, потому что тип создаётся один раз
#: и должен совпасть с тем, что ожидает код.
WATCHED_KIND = sa.Enum("ours", "merchant", "other", name="watched_kind")


def upgrade() -> None:
    """Адреса, которые владелец сервиса решил помнить, и деньги бизнеса в учёте.

    Нужны для прямого доступа к переводам и балансам: адрес приёма собственных
    платежей, кошелёк для газа, адрес мерчанта при разборе. Без хранения эти
    строки пришлось бы вставлять руками каждый раз — и однажды вставить не ту.

    Уникальность по паре «сеть + канонический адрес»: один адрес в двух
    написаниях (например, Tron в base58 и в hex) не должен превращаться
    в две записи.

    Второе изменение — `ledger_entries.merchant_id` становится необязательным.
    Движения бывают не только у мерчанта: деньги бизнеса (оплата пакетов)
    ничьи, и раньше их нельзя было записать вовсе.

    Тип перечисления НЕ создаётся здесь отдельно: `create_table` создаёт его
    сам, и явный вызов приводил к ошибке «type already exists» на PostgreSQL.
    Проверено на живой базе — миграция падала именно так.
    """
    op.create_table(
        "watched_addresses",
        sa.Column(
            "id",
            sa.BigInteger().with_variant(sa.Integer(), "sqlite"),
            autoincrement=True,
            nullable=False,
        ),
        sa.Column("network", sa.String(length=32), nullable=False),
        sa.Column("address", sa.String(length=128), nullable=False),
        sa.Column("address_norm", sa.String(length=128), nullable=False),
        sa.Column("label", sa.String(length=255), nullable=False),
        sa.Column("kind", WATCHED_KIND, nullable=False),
        sa.Column("is_active", sa.Boolean(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("(CURRENT_TIMESTAMP)"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("network", "address_norm", name="uq_watched_address"),
    )
    op.create_index(
        "ix_watched_addresses_network", "watched_addresses", ["network"], unique=False
    )

    # SQLite не умеет менять колонки на месте, а база на нём — только
    # локальная: тесты собирают схему из моделей, где колонка уже
    # необязательная. В проде (PostgreSQL) ограничение снимается здесь.
    if op.get_bind().dialect.name != "sqlite":
        op.alter_column(
            "ledger_entries",
            "merchant_id",
            existing_type=sa.BigInteger(),
            nullable=True,
        )


def downgrade() -> None:
    """Откат, который НЕ восстанавливает прежнее ограничение целиком.

    `ledger_entries.merchant_id` остаётся необязательным, и это осознанно:
    чтобы вернуть NOT NULL, пришлось бы либо удалить записи о деньгах бизнеса
    (то есть стереть доход), либо приписать их произвольному мерчанту (то есть
    испортить чужой баланс). Ни то, ни другое недопустимо, поэтому после
    отката модель прежней ревизии будет считать колонку обязательной, а база —
    нет. Знать об этом честнее, чем получить «откат прошёл успешно»
    и потерянные записи.
    """
    op.drop_index("ix_watched_addresses_network", table_name="watched_addresses")
    op.drop_table("watched_addresses")
    # Тип перечисления остаётся после drop_table, и повторный upgrade
    # наткнулся бы на него. Убираем явно; SQLite типов не знает.
    if op.get_bind().dialect.name != "sqlite":
        WATCHED_KIND.drop(op.get_bind(), checkfirst=True)
