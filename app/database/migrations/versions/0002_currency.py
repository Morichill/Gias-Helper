"""Исходная стоимость в валюте публикации. Сохранить суммы из версии 0001."""

import sqlalchemy as sa
from alembic import op

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    for name in ("tenders", "lot_items"):
        op.add_column(name, sa.Column("amount", sa.Integer(), nullable=True))
        op.add_column(
            name, sa.Column("currency", sa.String(), server_default="BYN", nullable=False)
        )
        op.execute(sa.text(f"UPDATE {name} SET amount = budget_byn"))


def downgrade() -> None:
    for name in ("lot_items", "tenders"):
        op.drop_column(name, "currency")
        op.drop_column(name, "amount")
