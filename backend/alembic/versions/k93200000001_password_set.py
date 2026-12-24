"""Add users.password_set (#932)."""

import sqlalchemy as sa
from alembic import op

revision = "k93200000001"
down_revision = "k93100000001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "users",
        sa.Column("password_set", sa.Boolean(), nullable=False, server_default=sa.text("true")),
    )


def downgrade() -> None:
    op.drop_column("users", "password_set")
