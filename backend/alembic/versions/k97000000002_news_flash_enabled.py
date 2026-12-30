"""Add users.news_flash_enabled boolean column (#970).

Revision ID: k97000000002
Revises: k97000000001
Create Date: 2026-12-30
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "k97000000002"
down_revision: str | Sequence[str] | None = "k97000000001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "users",
        sa.Column(
            "news_flash_enabled",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("false"),
        ),
    )


def downgrade() -> None:
    op.drop_column("users", "news_flash_enabled")
