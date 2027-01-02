"""Invite issuance and atomic redeem (Ring 1-B design.md §6.4)."""

from __future__ import annotations

import hashlib
import secrets
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy import func, or_, select, update
from sqlalchemy.orm import Session

from app.models.invite import Invite
from app.models.user import User
from app.models.waitlist_entry import WaitlistEntry
from app.services.user_purge import _normalize_email as _normalize_email

INVITE_REJECTED_MESSAGE = "signup rejected"
_DEFAULT_TTL = timedelta(days=14)


class InviteRejected(Exception):
    """Invite cannot be used. Message is always INVITE_REJECTED_MESSAGE —
    callers must not distinguish missing / used / expired / mismatched."""


class EmailAlreadyRegistered(Exception):
    """Issue #188: invite creation was asked to bind an email that already
    belongs to a user account. Admin-surface only — the public redeem flow
    keeps its undistinguishable InviteRejected contract."""


def signup_email_taken(session: Session, email: str) -> bool:
    """The ONE email-taken lookup for both signup and invite creation.

    Callers pass the already-normalized address (strip + lowercase). Bare
    `users.email` predicate, no status filter — signup rejects a suspended
    user's mailbox exactly like an active one. PR #219 review: both call
    sites must import this helper so the two checks cannot drift.
    """
    existing = session.execute(select(User.id).where(User.email == email)).scalar_one_or_none()
    return existing is not None


@dataclass(frozen=True)
class IssuedInvite:
    id: uuid.UUID
    token: str
    email: str | None
    expires_at: datetime
    created_at: datetime


def hash_invite_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def create_invite(
    session: Session,
    *,
    created_by: uuid.UUID,
    email: str | None = None,
    expires_at: datetime | None = None,
    expires_days: int = 14,
    waitlist_entry_id: uuid.UUID | None = None,
    ops_agent: str | None = None,
) -> IssuedInvite:
    email_n = _normalize_email(email)
    if email_n is not None and signup_email_taken(session, email_n):
        raise EmailAlreadyRegistered(email_n)
    token = secrets.token_urlsafe(24)
    created_at = datetime.now(tz=UTC)
    if expires_at is None:
        expires_at = created_at + timedelta(days=expires_days)
    row = Invite(
        token_hash=hash_invite_token(token),
        email=email_n,
        created_by=created_by,
        ops_agent=ops_agent,
        waitlist_entry_id=waitlist_entry_id,
        expires_at=expires_at,
        created_at=created_at,
    )
    session.add(row)
    session.flush()
    return IssuedInvite(
        id=row.id,
        token=token,
        email=row.email,
        expires_at=row.expires_at,
        created_at=row.created_at,
    )


def redeem_invite(session: Session, token: str, *, used_by: uuid.UUID, email: str) -> uuid.UUID:
    """Atomically consume an unused, unrevoked, unexpired invite.

    The `used_at IS NULL` predicate lives in the UPDATE WHERE, not in a
    prior SELECT — two concurrent redeemers cannot both succeed.
    """
    email_n = _normalize_email(email)
    stmt = (
        update(Invite)
        .where(
            Invite.token_hash == hash_invite_token(token),
            Invite.used_at.is_(None),
            Invite.revoked_at.is_(None),
            Invite.expires_at > func.now(),
            or_(Invite.email.is_(None), Invite.email == email_n),
        )
        .values(used_at=func.now(), used_by_user_id=used_by)
        .returning(Invite.id)
    )
    invite_id = session.execute(stmt).scalar_one_or_none()
    if invite_id is None:
        raise InviteRejected(INVITE_REJECTED_MESSAGE)
    return invite_id


def revoke_invite(session: Session, invite_id: uuid.UUID) -> None:
    row = session.get(Invite, invite_id)
    if row is None:
        raise LookupError("invite not found")
    if row.revoked_at is None:
        row.revoked_at = datetime.now(tz=UTC)
        session.flush()


def list_invites(session: Session) -> list[Invite]:
    return list(session.execute(select(Invite).order_by(Invite.created_at.desc())).scalars().all())


def resolve_attribution(
    session: Session, invite_id: uuid.UUID | None, *, email: str, root_id: uuid.UUID
) -> tuple[uuid.UUID, uuid.UUID]:
    if invite_id is None:
        entry = session.scalar(
            select(WaitlistEntry).where(
                WaitlistEntry.email == email,
                WaitlistEntry.source == "referral",
            )
        )
    else:
        invite = session.get(Invite, invite_id)
        entry = (
            session.get(WaitlistEntry, invite.waitlist_entry_id)
            if invite and invite.waitlist_entry_id
            else None
        )
    referrer = (
        session.get(User, entry.referrer_user_id)
        if entry and entry.source == "referral" and entry.referrer_user_id
        else None
    )
    return (referrer.id, referrer.invited_by or root_id) if referrer else (root_id, root_id)
