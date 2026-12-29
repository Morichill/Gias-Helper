"""Локальное отслеживание закупок и следующие действия."""

import sqlalchemy as sa
from alembic import op

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("tenders", sa.Column("follow_up", sa.JSON(none_as_null=True), nullable=True))
    tenders = sa.table(
        "tenders",
        sa.column("workflow", sa.String),
        sa.column("revision", sa.Integer),
        sa.column("follow_up", sa.JSON(none_as_null=True)),
    )
    op.execute(
        tenders.update()
        .where(tenders.c.workflow.in_(["in_progress", "submitted"]))
        .values(follow_up=sa.func.json_object("seen_revision", tenders.c.revision)),
    )


def downgrade() -> None:
    op.drop_column("tenders", "follow_up")
