"""Add users.email_sections for per-user briefing email section selection (#967).

Revision ID: k96700000001
Revises: k96000000001
Create Date: 2026-12-27
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "k96700000001"
down_revision: str | Sequence[str] | None = "k96000000001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_DEFAULT_SECTIONS_SQL = "ARRAY['portfolio','macro','calendar','holdings','exposure']::text[]"


def upgrade() -> None:
    op.add_column(
        "users",
        sa.Column(
            "email_sections",
            postgresql.ARRAY(sa.Text()),
            nullable=False,
            server_default=sa.text(_DEFAULT_SECTIONS_SQL),
        ),
    )
    op.create_check_constraint(
        "ck_users_email_sections",
        "users",
        f"email_sections <@ {_DEFAULT_SECTIONS_SQL}",
    )


def downgrade() -> None:
    op.drop_constraint("ck_users_email_sections", "users", type_="check")
    op.drop_column("users", "email_sections")
