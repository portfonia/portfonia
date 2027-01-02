"""Add new_account_email to email_verifications purpose CHECK (#999).

Revision ID: k99900000001
Revises: k98700000001
Create Date: 2027-01-02
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "k99900000001"
down_revision: str | Sequence[str] | None = "k98700000001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_PREVIOUS_PURPOSES = ("account_email", "delivery_email", "ops_manual")
_NEW_PURPOSES = (*_PREVIOUS_PURPOSES, "new_account_email")


def _in_list_sql(column: str, values: tuple[str, ...]) -> str:
    quoted = ", ".join(f"'{v}'" for v in sorted(values))
    return f"{column} IN ({quoted})"


def upgrade() -> None:
    op.drop_constraint("purpose", "email_verifications", type_="check")
    op.create_check_constraint(
        "purpose", "email_verifications", _in_list_sql("purpose", _NEW_PURPOSES)
    )


def downgrade() -> None:
    op.execute(sa.text("DELETE FROM email_verifications WHERE purpose = 'new_account_email'"))
    op.drop_constraint("purpose", "email_verifications", type_="check")
    op.create_check_constraint(
        "purpose", "email_verifications", _in_list_sql("purpose", _PREVIOUS_PURPOSES)
    )
