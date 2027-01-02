"""Add users.google_subject unique column (#1000).

Revision ID: k10000000001
Revises: k99900000001
Create Date: 2027-01-02
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "k10000000001"
down_revision: str | Sequence[str] | None = "k99900000001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("users", sa.Column("google_subject", sa.Text(), nullable=True))
    op.create_unique_constraint("uq_users_google_subject", "users", ["google_subject"])


def downgrade() -> None:
    op.drop_constraint("uq_users_google_subject", "users", type_="unique")
    op.drop_column("users", "google_subject")
