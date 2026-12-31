"""Resolves a user_id to the account-level facts callers need about them."""

from __future__ import annotations

from typing import Literal
from uuid import UUID

from sqlalchemy.orm import Session

from app.models.user import User

RecipientPurpose = Literal["account_email", "delivery_email"]


def recipient_email_with_purpose(
    session: Session, user_id: UUID
) -> tuple[str, RecipientPurpose] | None:
    """Return the content-email address for *user_id* plus its purpose (#979).

    Returns `None` for a missing/inactive user or when `email_recipient == 'none'`.
    Otherwise returns the chosen address if verified, else the other address if
    verified, else `None`.
    """
    user = session.get(User, user_id)
    if user is None or user.status != "active" or user.email_recipient == "none":
        return None
    account_ok = user.email_verified_at is not None
    backup_ok = bool(user.delivery_email) and user.delivery_email_verified_at is not None
    if user.email_recipient == "backup":
        if backup_ok and user.delivery_email is not None:
            return user.delivery_email, "delivery_email"
        if account_ok:
            return user.email, "account_email"
        return None
    if account_ok:
        return user.email, "account_email"
    if backup_ok and user.delivery_email is not None:
        return user.delivery_email, "delivery_email"
    return None


def notice_recipient_with_purpose(
    session: Session, user_id: UUID
) -> tuple[str, RecipientPurpose] | None:
    """Return the address for account/security/subscription notices (#979).

    Uses the content recipient when available, else falls back to the verified
    account address (e.g. while content emails are paused), else `None`.
    """
    resolved = recipient_email_with_purpose(session, user_id)
    if resolved is not None:
        return resolved
    user = session.get(User, user_id)
    if user is None or user.status != "active":
        return None
    if user.email_verified_at is not None:
        return user.email, "account_email"
    return None


def recipient_email(session: Session, user_id: UUID) -> str | None:
    """Return the content email address for *user_id*, or `None`."""
    resolved = recipient_email_with_purpose(session, user_id)
    return None if resolved is None else resolved[0]
