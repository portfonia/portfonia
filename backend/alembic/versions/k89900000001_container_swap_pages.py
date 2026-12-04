"""Store container swap counters with host samples (#899)."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "k89900000001"
down_revision = "k88800000001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("host_samples", sa.Column("container_swap_pages", JSONB(), nullable=True))


def downgrade() -> None:
    op.drop_column("host_samples", "container_swap_pages")
