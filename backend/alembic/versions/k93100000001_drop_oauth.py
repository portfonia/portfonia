"""Drop oauth_requests and oauth_clients tables (#931)."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB, TIMESTAMP, UUID

revision = "k93100000001"
down_revision = "k92700000001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.drop_index("ix_oauth_requests_user_id", table_name="oauth_requests")
    op.drop_index("ix_oauth_requests_client_id", table_name="oauth_requests")
    op.drop_table("oauth_requests")
    op.drop_table("oauth_clients")


def downgrade() -> None:
    op.create_table(
        "oauth_clients",
        sa.Column(
            "client_id",
            UUID(as_uuid=True),
            primary_key=True,
            server_default=sa.text("gen_random_uuid()"),
        ),
        sa.Column("client_name", sa.Text(), nullable=False),
        sa.Column("redirect_uris", JSONB(), nullable=False),
        sa.Column("auth_method", sa.Text(), nullable=False),
        sa.Column("secret_hash", sa.Text(), nullable=True),
        sa.Column(
            "created_at",
            TIMESTAMP(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column("approved_at", TIMESTAMP(timezone=True), nullable=True),
        sa.CheckConstraint(
            "auth_method IN ('none', 'client_secret_post', 'client_secret_basic')",
            name="ck_oauth_clients_auth_method",
        ),
    )
    op.create_table(
        "oauth_requests",
        sa.Column(
            "id",
            UUID(as_uuid=True),
            primary_key=True,
            server_default=sa.text("gen_random_uuid()"),
        ),
        sa.Column(
            "client_id",
            UUID(as_uuid=True),
            sa.ForeignKey("oauth_clients.client_id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("redirect_uri", sa.Text(), nullable=False),
        sa.Column("state", sa.Text(), nullable=True),
        sa.Column("code_challenge", sa.Text(), nullable=False),
        sa.Column(
            "created_at",
            TIMESTAMP(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column("expires_at", TIMESTAMP(timezone=True), nullable=False),
        sa.Column(
            "user_id",
            UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=True,
        ),
        sa.Column("permission", sa.Text(), nullable=True),
        sa.Column("code_hash", sa.Text(), nullable=True, unique=True),
        sa.Column("code_expires_at", TIMESTAMP(timezone=True), nullable=True),
        sa.Column("used_at", TIMESTAMP(timezone=True), nullable=True),
    )
    op.create_index("ix_oauth_requests_client_id", "oauth_requests", ["client_id"])
    op.create_index("ix_oauth_requests_user_id", "oauth_requests", ["user_id"])
