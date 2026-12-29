"""Рабочая карточка подготовки заявки."""

import sqlalchemy as sa
from alembic import op

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("tenders", sa.Column("bid_plan", sa.JSON(none_as_null=True), nullable=True))


def downgrade() -> None:
    op.drop_column("tenders", "bid_plan")
