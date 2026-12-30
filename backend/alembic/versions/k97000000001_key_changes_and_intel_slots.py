"""Add news_instruments.assessment, midday/evening intel slots, and key_changes email section (#970).

Revision ID: k97000000001
Revises: k96700000001
Create Date: 2026-12-30
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "k97000000001"
down_revision: str | Sequence[str] | None = "k96700000001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_OLD_SECTIONS_SQL = "ARRAY['portfolio','macro','calendar','holdings','exposure']::text[]"
_NEW_SECTIONS_SQL = (
    "ARRAY['key_changes','portfolio','macro','calendar','holdings','exposure']::text[]"
)


def upgrade() -> None:
    op.add_column(
        "news_instruments",
        sa.Column("assessment", postgresql.JSONB(none_as_null=True), nullable=True),
    )

    op.drop_constraint(op.f("ck_intel_slot_runs_slot"), "intel_slot_runs", type_="check")
    op.create_check_constraint(
        op.f("ck_intel_slot_runs_slot"),
        "intel_slot_runs",
        "slot IN ('pre_open','midday','post_close','evening')",
    )

    op.drop_constraint("ck_users_email_sections", "users", type_="check")
    op.alter_column(
        "users",
        "email_sections",
        server_default=sa.text(_NEW_SECTIONS_SQL),
    )
    op.create_check_constraint(
        "ck_users_email_sections",
        "users",
        f"email_sections <@ {_NEW_SECTIONS_SQL}",
    )
    op.execute(
        sa.text(
            "UPDATE users "
            "SET email_sections = ARRAY['key_changes']::text[] || email_sections "
            "WHERE cardinality(email_sections) > 0 "
            "AND NOT ('key_changes' = ANY(email_sections))"
        )
    )


def downgrade() -> None:
    op.execute(
        sa.text(
            "UPDATE users "
            "SET email_sections = array_remove(email_sections, 'key_changes') "
            "WHERE 'key_changes' = ANY(email_sections)"
        )
    )
    op.drop_constraint("ck_users_email_sections", "users", type_="check")
    op.alter_column(
        "users",
        "email_sections",
        server_default=sa.text(_OLD_SECTIONS_SQL),
    )
    op.create_check_constraint(
        "ck_users_email_sections",
        "users",
        f"email_sections <@ {_OLD_SECTIONS_SQL}",
    )

    op.drop_constraint(op.f("ck_intel_slot_runs_slot"), "intel_slot_runs", type_="check")
    op.execute(
        sa.text(
            "ALTER TABLE intel_slot_runs "
            "ADD CONSTRAINT ck_intel_slot_runs_slot "
            "CHECK (slot IN ('pre_open','post_close')) NOT VALID"
        )
    )

    op.drop_column("news_instruments", "assessment")
