"""Add account retention tracking columns on users (#987).

Revision ID: k98700000001
Revises: k97900000001
Create Date: 2027-01-01
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "k98700000001"
down_revision: str | Sequence[str] | None = "k97900000001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "users",
        sa.Column(
            "deletion_warnings_sent",
            sa.SmallInteger(),
            nullable=False,
            server_default=sa.text("0"),
        ),
    )
    op.add_column(
        "users",
        sa.Column("deletion_warned_on", sa.Date(), nullable=True),
    )
    op.add_column(
        "users",
        sa.Column("refund_notice_deadline", sa.Date(), nullable=True),
    )
    op.create_check_constraint(
        op.f("ck_users_deletion_warnings_sent"),
        "users",
        "deletion_warnings_sent BETWEEN 0 AND 3",
    )


def downgrade() -> None:
    op.drop_constraint(op.f("ck_users_deletion_warnings_sent"), "users", type_="check")
    op.drop_column("users", "refund_notice_deadline")
    op.drop_column("users", "deletion_warned_on")
    op.drop_column("users", "deletion_warnings_sent")
