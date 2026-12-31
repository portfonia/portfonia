"""Add users.email_recipient for verified backup email selection (#979).

Revision ID: k97900000001
Revises: k97000000002
Create Date: 2026-12-31
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "k97900000001"
down_revision: str | Sequence[str] | None = "k97000000002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "users",
        sa.Column(
            "email_recipient",
            sa.Text(),
            nullable=False,
            server_default=sa.text("'account'"),
        ),
    )
    op.create_check_constraint(
        "ck_users_email_recipient",
        "users",
        "email_recipient IN ('account', 'backup', 'none')",
    )
    op.execute(
        "UPDATE users SET email_recipient = 'backup' "
        "WHERE delivery_email IS NOT NULL AND delivery_email_verified_at IS NOT NULL"
    )


def downgrade() -> None:
    op.drop_constraint("ck_users_email_recipient", "users", type_="check")
    op.drop_column("users", "email_recipient")
