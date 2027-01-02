"""Receiving email address state and mutations (#979)."""

from __future__ import annotations

import logging
import re
from datetime import UTC, datetime
from typing import Literal
from uuid import UUID

from fastapi import Request
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.core.rate_limit import rate_limit_enforce_resend_verification
from app.core.timezones import ET
from app.models.email_verification import EmailVerification
from app.models.user import User
from app.schemas.me import EmailDeliveryOut
from app.services import user_activity
from app.services.email_verification import (
    ResendTooSoon,
    VerificationSendFailed,
    create_verification,
)
from app.services.user_directory import recipient_email_with_purpose

logger = logging.getLogger(__name__)

_EMAIL_RE = re.compile(r"^[^\s@]+@[^\s@.,;<>():\"']+(\.[^\s@.,;<>():\"']+)+$")

_STEP_PAUSED = (
    "Emails are off because the user unsubscribed or reported an email as spam. "
    "Tell the user that the subscription still charges and that briefings remain "
    "on the website and in this API. Turn emails on only when the user asks: ask "
    "which verified address to use, then PUT /agent/v1/email-recipient."
)
_STEP_NONE_UNVERIFIED = (
    "No address is verified, so no emails are sent, while an active "
    "subscription still charges. The user must open the verification link "
    "sent to them, or sign in at https://portfonia.com/profile to send a new one."
)
_STEP_BACKUP_PENDING = (
    "Ask the user to open the link sent to the backup address. Only the user "
    "can do this. Emails switch to it automatically; check again with "
    "GET /agent/v1/account."
)
_STEP_BACKUP_UNDELIVERABLE = (
    "The message could not be delivered. Check the address with the user, "
    "then POST /agent/v1/backup-email with the correct one."
)
_STEP_BACKUP_UNVERIFIED = (
    "The backup address is not verified. Post the same address again to send a "
    "new link, or remove it."
)

CONFIRMATION_REQUIRED_MESSAGE = (
    "Your account email is not verified. Removing the backup email means no "
    "emails will be sent until you verify your account email, while your "
    "subscription keeps charging. Repeat with confirm=true to remove it."
)


class EmailRecipientError(Exception):
    def __init__(self, status_code: int, code: str, message: str) -> None:
        self.status_code = status_code
        self.code = code
        self.message = message
        super().__init__(message)


def _lock_user(session: Session, user_id: UUID) -> User:
    user = session.get(User, user_id, with_for_update=True, populate_existing=True)
    assert user is not None
    return user


def _latest_backup_verification(
    session: Session, user_id: UUID, *, email: str | None = None
) -> EmailVerification | None:
    conditions = [
        EmailVerification.user_id == user_id,
        EmailVerification.purpose == "delivery_email",
        EmailVerification.status.in_(["pending", "undeliverable"]),
    ]
    if email is not None:
        conditions.append(EmailVerification.email == email)
    return session.execute(
        select(EmailVerification)
        .where(*conditions)
        .order_by(EmailVerification.last_sent_at.desc(), EmailVerification.id.desc())
        .limit(1)
    ).scalar_one_or_none()


def _record_setting(
    session: Session,
    user_id: UUID,
    setting: str,
    value: str,
    request: Request | None,
    source: str | None,
) -> None:
    details: dict[str, object] = {"setting": setting, "value": value}
    if source is not None:
        details["source"] = source
    user_activity.record(session, user_id, "settings", details, request)


def state(session: Session, user: User) -> EmailDeliveryOut:
    latest = _latest_backup_verification(session, user.id, email=user.delivery_email)
    backup_email = (
        user.delivery_email
        if user.delivery_email is not None
        else (latest.email if latest is not None else None)
    )
    now = datetime.now(UTC)
    backup_status: Literal["none", "pending", "undeliverable", "unverified", "verified"]
    if user.delivery_email is not None and user.delivery_email_verified_at is not None:
        backup_status = "verified"
    elif latest is not None:
        if latest.status == "undeliverable":
            backup_status = "undeliverable"
        elif latest.expires_at < now:
            backup_status = "unverified"
        else:
            backup_status = "pending"
    elif user.delivery_email is not None:
        backup_status = "unverified"
    else:
        backup_status = "none"

    resolved = recipient_email_with_purpose(session, user.id)
    recipient: Literal["account", "backup", "none"]
    if resolved is None:
        recipient = "none"
    elif resolved[1] == "delivery_email":
        recipient = "backup"
    else:
        recipient = "account"

    account_verified = user.email_verified_at is not None
    paused = user.email_recipient == "none"
    next_steps: list[str] = []
    if paused:
        next_steps.append(_STEP_PAUSED)
    if not account_verified and backup_status != "verified":
        next_steps.append(_STEP_NONE_UNVERIFIED)
    if backup_status == "pending":
        next_steps.append(_STEP_BACKUP_PENDING)
    elif backup_status == "undeliverable":
        next_steps.append(_STEP_BACKUP_UNDELIVERABLE)
    elif backup_status == "unverified":
        next_steps.append(_STEP_BACKUP_UNVERIFIED)

    return EmailDeliveryOut(
        account_email=user.email,
        account_email_verified=account_verified,
        backup_email=backup_email,
        backup_email_status=backup_status,
        recipient=recipient,
        paused=paused,
        next_steps=next_steps,
    )


def enqueue_recipient_notice(user_id: UUID, new_recipient: str) -> None:
    from app.tasks.notification_tasks import send_email_recipient_notice_task

    changed_at_et = datetime.now(tz=ET).strftime("%Y-%m-%d %H:%M ET")
    try:
        send_email_recipient_notice_task.delay(str(user_id), new_recipient, changed_at_et)
    except Exception:
        logger.error("Email recipient change notice enqueue failed user_id=%s", user_id)


def normalize_and_validate_email(email: str) -> str:
    normalized = email.strip().lower()
    if (
        not normalized
        or len(normalized) > 254
        or any(ch in normalized for ch in ("\r", "\n"))
        or _EMAIL_RE.fullmatch(normalized) is None
    ):
        raise ValueError("invalid_email")
    return normalized


def request_backup(
    session: Session,
    user: User,
    email: str,
    *,
    request: Request | None = None,
    source: str | None = None,
) -> EmailDeliveryOut:
    locked = _lock_user(session, user.id)
    try:
        normalized = normalize_and_validate_email(email)
    except ValueError:
        session.rollback()
        raise EmailRecipientError(422, "invalid_email", "Enter a valid email address.") from None
    if normalized == locked.email.strip().lower():
        session.rollback()
        raise EmailRecipientError(
            422, "same_as_account", "Backup email must differ from the account email."
        )
    if locked.delivery_email is not None and locked.delivery_email.strip().lower() != normalized:
        session.rollback()
        raise EmailRecipientError(
            409,
            "backup_email_exists",
            "Remove the current backup email before adding a different one.",
        )
    if (
        locked.delivery_email is not None
        and locked.delivery_email.strip().lower() == normalized
        and locked.delivery_email_verified_at is not None
    ):
        _record_setting(session, locked.id, "backup_email", "requested", request, source)
        session.commit()
        return state(session, locked)

    try:
        rate_limit_enforce_resend_verification(user_id=str(locked.id), email=normalized)
        create_verification(session, email=normalized, purpose="delivery_email", user_id=locked.id)
    except ResendTooSoon:
        session.rollback()
        raise EmailRecipientError(
            429,
            "resend_too_soon",
            "A verification for this user and purpose was already sent less than 60s ago.",
        ) from None
    except VerificationSendFailed:
        session.rollback()
        raise EmailRecipientError(
            502,
            "verification_send_failed",
            "Failed to send the verification email; no local data was touched, retry.",
        ) from None
    except Exception:
        session.rollback()
        raise
    _record_setting(session, locked.id, "backup_email", "requested", request, source)
    session.commit()
    return state(session, locked)


def select_recipient(
    session: Session,
    user: User,
    recipient: Literal["account", "backup"],
    *,
    request: Request | None = None,
    source: str | None = None,
) -> EmailDeliveryOut:
    locked = _lock_user(session, user.id)
    if recipient == "account":
        if locked.email_verified_at is None:
            session.rollback()
            raise EmailRecipientError(409, "email_not_verified", "Account email is not verified.")
    else:
        if locked.delivery_email is None or locked.delivery_email_verified_at is None:
            session.rollback()
            raise EmailRecipientError(409, "email_not_verified", "Backup email is not verified.")

    before = recipient_email_with_purpose(session, locked.id)
    locked.email_recipient = recipient
    session.flush()
    after = recipient_email_with_purpose(session, locked.id)
    notify_new_recipient = (
        after[0]
        if before != after and after is not None and locked.email_verified_at is not None
        else None
    )
    _record_setting(session, locked.id, "email_recipient", recipient, request, source)
    session.commit()
    if notify_new_recipient is not None:
        enqueue_recipient_notice(locked.id, notify_new_recipient)
    return state(session, locked)


def remove_backup(
    session: Session,
    user: User,
    *,
    confirm: bool = False,
    request: Request | None = None,
    source: str | None = None,
) -> EmailDeliveryOut:
    locked = _lock_user(session, user.id)
    backup_verified = (
        locked.delivery_email is not None and locked.delivery_email_verified_at is not None
    )
    if backup_verified and locked.email_verified_at is None and not confirm:
        session.rollback()
        raise EmailRecipientError(409, "confirmation_required", CONFIRMATION_REQUIRED_MESSAGE)

    latest = _latest_backup_verification(session, locked.id)
    if locked.delivery_email is None and latest is None:
        _record_setting(session, locked.id, "backup_email", "removed", request, source)
        session.commit()
        return state(session, locked)

    before = recipient_email_with_purpose(session, locked.id)
    locked.delivery_email = None
    locked.delivery_email_verified_at = None
    if locked.email_recipient == "backup":
        locked.email_recipient = "account"
    session.execute(
        update(EmailVerification)
        .where(
            EmailVerification.user_id == locked.id,
            EmailVerification.purpose == "delivery_email",
            EmailVerification.status.in_(["pending", "undeliverable"]),
        )
        .values(status="superseded")
    )
    session.flush()
    after = recipient_email_with_purpose(session, locked.id)
    notify_new_recipient = (
        after[0]
        if before != after and after is not None and locked.email_verified_at is not None
        else None
    )
    _record_setting(session, locked.id, "backup_email", "removed", request, source)
    session.commit()
    if notify_new_recipient is not None:
        enqueue_recipient_notice(locked.id, notify_new_recipient)
    return state(session, locked)
