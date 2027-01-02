"""Account email change service (#999)."""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from typing import Literal
from uuid import UUID

from fastapi import Request
from sqlalchemy import and_, or_, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.rate_limit import rate_limit_enforce_resend_verification
from app.core.timezones import ET
from app.models.email_verification import EmailVerification
from app.models.user import User
from app.services import user_activity
from app.services.auth_provider import AuthProviderError, set_auth_email
from app.services.credit_ledger import grant_signup_credits
from app.services.email_recipient import normalize_and_validate_email
from app.services.email_sender import send_ops_alert
from app.services.email_verification import (
    ResendTooSoon,
    VerificationSendFailed,
    create_verification,
)
from app.services.invites import signup_email_taken

logger = logging.getLogger(__name__)


class AccountEmailError(Exception):
    def __init__(self, status_code: int, code: str, message: str) -> None:
        self.status_code = status_code
        self.code = code
        self.message = message
        super().__init__(message)


def _lock_user(session: Session, user_id: UUID) -> User:
    user = session.get(User, user_id, with_for_update=True, populate_existing=True)
    assert user is not None
    return user


def _enqueue_old_address_notice(user_id: UUID, old_email: str) -> None:
    from app.tasks.notification_tasks import send_account_email_changed_notice_task

    changed_at_et = datetime.now(tz=ET).strftime("%Y-%m-%d %H:%M ET")
    try:
        send_account_email_changed_notice_task.delay(str(user_id), old_email, changed_at_et)
    except Exception:
        logger.error("Account email changed notice enqueue failed user_id=%s", user_id)


def apply_change(
    session: Session,
    locked_user: User,
    new_email: str,
    *,
    swap: bool,
    now: datetime,
) -> None:
    """Apply an account email change on a locked user row and own the commit."""
    user_id = locked_user.id
    auth_subject = locked_user.auth_subject
    old_email = locked_user.email
    old_verified_at = locked_user.email_verified_at
    normalized_new = new_email.strip().lower()

    if swap:
        locked_user.email = normalized_new
        locked_user.email_verified_at = locked_user.delivery_email_verified_at
        locked_user.delivery_email = old_email
        locked_user.delivery_email_verified_at = old_verified_at
    else:
        locked_user.email = normalized_new
        locked_user.email_verified_at = now
        if (
            locked_user.delivery_email is not None
            and locked_user.delivery_email.strip().lower() == normalized_new
        ):
            locked_user.delivery_email = None
            locked_user.delivery_email_verified_at = None

    if locked_user.email_recipient != "none":
        locked_user.email_recipient = "account"

    session.execute(
        update(EmailVerification)
        .where(
            EmailVerification.user_id == user_id,
            EmailVerification.status.in_(["pending", "undeliverable"]),
            or_(
                EmailVerification.purpose.in_(["account_email", "new_account_email"]),
                and_(
                    EmailVerification.purpose == "delivery_email",
                    EmailVerification.email == normalized_new,
                ),
            ),
        )
        .values(status="superseded")
    )

    try:
        session.flush()
    except IntegrityError:
        session.rollback()
        raise AccountEmailError(
            409, "email_unavailable", "This email address cannot be used."
        ) from None

    grant_signup_credits(session, locked_user)

    if auth_subject is None:
        session.rollback()
        raise AuthProviderError("missing auth subject")

    try:
        set_auth_email(auth_subject, normalized_new)
        session.commit()
    except Exception:
        try:
            set_auth_email(auth_subject, old_email)
        except Exception:
            send_ops_alert("account email Auth rollback failed", str(user_id))
        finally:
            session.rollback()
        raise

    if old_verified_at is not None:
        _enqueue_old_address_notice(user_id, old_email)


def request_change(
    session: Session,
    user_id: UUID,
    email: str,
    request: Request | None = None,
) -> Literal["changed", "verification_sent"]:
    """Validate and either swap with verified backup or send a new_account_email link."""
    locked = _lock_user(session, user_id)
    try:
        normalized = normalize_and_validate_email(email)
    except ValueError:
        session.rollback()
        raise AccountEmailError(422, "invalid_email", "Enter a valid email address.") from None

    if normalized == locked.email.strip().lower():
        session.rollback()
        raise AccountEmailError(422, "same_as_account", "This is already your account email.")

    if signup_email_taken(session, normalized):
        session.rollback()
        raise AccountEmailError(409, "email_unavailable", "This email address cannot be used.")

    if (
        locked.delivery_email is not None
        and locked.delivery_email.strip().lower() == normalized
        and locked.delivery_email_verified_at is not None
    ):
        apply_change(session, locked, normalized, swap=True, now=datetime.now(UTC))
        return "changed"

    try:
        rate_limit_enforce_resend_verification(user_id=str(locked.id), email=normalized)
        new_record = create_verification(
            session, email=normalized, purpose="new_account_email", user_id=locked.id
        )
    except ResendTooSoon:
        session.rollback()
        raise AccountEmailError(
            429,
            "resend_too_soon",
            "A verification for this user and purpose was already sent less than 60s ago.",
        ) from None
    except VerificationSendFailed:
        session.rollback()
        raise AccountEmailError(
            502,
            "verification_send_failed",
            "Failed to send the verification email; no local data was touched, retry.",
        ) from None
    except Exception:
        session.rollback()
        raise

    session.execute(
        update(EmailVerification)
        .where(
            EmailVerification.user_id == user_id,
            EmailVerification.purpose == "new_account_email",
            EmailVerification.status == "undeliverable",
            EmailVerification.id != new_record.id,
        )
        .values(status="superseded")
    )
    user_activity.record(
        session,
        user_id,
        "settings",
        {"setting": "account_email", "value": "requested"},
        request,
    )
    session.commit()
    return "verification_sent"
