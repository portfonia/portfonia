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
    """Return the address a content email for *user_id* should be sent to, plus
    which `users` field it came from (issue #257, updated #979).

    Returns `None` for a missing/inactive user or when `email_recipient == 'none'`.
    Otherwise prefers the chosen address if verified, else the other address if
    verified, else `None`. The purpose is the matching
    `email_verifications.purpose` value so bounce/complaint handling and
    unsubscribe tokens know which field was used without a second lookup.

    An address only counts when its OWN `*_verified_at` timestamp is set
    (issue #276 Layer 2): the two fields never cover for each other, so an
    unverified `delivery_email` cannot ride on the account email's
    verification or vice versa — both-unverified means `None` (fail closed).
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
    """Return the content email address for *user_id* (see
    `recipient_email_with_purpose`).

    Returns `None` for a missing/non-active row, when content emails are paused,
    or when neither address is verified — callers must treat that as "do not
    send", never fall back to a default address. See `send_report_email`'s
    fail-closed handling in `email_sender.py`.
    """
    resolved = recipient_email_with_purpose(session, user_id)
    return None if resolved is None else resolved[0]
