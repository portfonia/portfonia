"""Web session tracking, device parsing, and revocation (#960)."""

from __future__ import annotations

from datetime import datetime, timedelta
from uuid import UUID

from fastapi import Request
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.core.idle_activity import ABSOLUTE_SESSION_LIFETIME_SECONDS, IDLE_TIMEOUT_SECONDS
from app.models.user_session import UserSession

REMEMBERED_IDLE_DAYS = 30
REMEMBER_RECENT_SIGN_IN_SECONDS = 10 * 60
LAST_SEEN_UPDATE_INTERVAL_SECONDS = 60
USER_AGENT_MAX_LEN = 512


def browser_user_agent(request: Request) -> str | None:
    """Return the request's User-Agent when it starts with Mozilla/, capped at 512 chars."""
    raw = request.headers.get("user-agent")
    if not raw or not raw.startswith("Mozilla/"):
        return None
    return raw[:USER_AGENT_MAX_LEN]


def parse_user_agent(ua: str | None) -> tuple[str | None, str | None]:
    """Return (browser, os) by substring match; anything else is None."""
    if not ua:
        return None, None
    browser: str | None = None
    if any(token in ua for token in ("Edg/", "EdgA/", "EdgiOS/", "Edge/")):
        browser = "Edge"
    elif "Chrome/" in ua or "CriOS/" in ua:
        browser = "Chrome"
    elif "Firefox/" in ua or "FxiOS/" in ua:
        browser = "Firefox"
    elif "Safari/" in ua:
        browser = "Safari"

    os_name: str | None = None
    if any(token in ua for token in ("iPhone", "iPad", "iPod")):
        os_name = "iOS"
    elif "Android" in ua:
        os_name = "Android"
    elif "Windows" in ua:
        os_name = "Windows"
    elif "Macintosh" in ua or "Mac OS X" in ua:
        os_name = "macOS"
    elif "Linux" in ua:
        os_name = "Linux"

    return browser, os_name


def is_session_active(row: UserSession, now: datetime) -> bool:
    if row.revoked_at is not None:
        return False
    if row.remembered:
        return (now - row.last_seen_at) <= timedelta(days=REMEMBERED_IDLE_DAYS)
    return (now - row.last_seen_at) <= timedelta(seconds=IDLE_TIMEOUT_SECONDS) and (
        now - row.signed_in_at
    ) <= timedelta(seconds=ABSOLUTE_SESSION_LIFETIME_SECONDS)


def list_active_sessions(session: Session, user_id: UUID, now: datetime) -> list[UserSession]:
    rows = session.scalars(
        select(UserSession)
        .where(UserSession.user_id == user_id, UserSession.revoked_at.is_(None))
        .order_by(UserSession.last_seen_at.desc())
    )
    return [row for row in rows if is_session_active(row, now)]


def revoke_session_by_id(session: Session, user_id: UUID, row_id: UUID, now: datetime) -> bool:
    row = session.scalar(
        select(UserSession).where(
            UserSession.id == row_id,
            UserSession.user_id == user_id,
            UserSession.revoked_at.is_(None),
        )
    )
    if row is None or not is_session_active(row, now):
        return False
    row.revoked_at = now
    return True


def revoke_current_session(session: Session, user_id: UUID, session_id: str, now: datetime) -> None:
    session.execute(
        update(UserSession)
        .where(
            UserSession.user_id == user_id,
            UserSession.session_id == session_id,
            UserSession.revoked_at.is_(None),
        )
        .values(revoked_at=now)
    )


def revoke_all_sessions(
    session: Session, user_id: UUID, now: datetime, *, keep_session_id: str | None = None
) -> None:
    stmt = update(UserSession).where(
        UserSession.user_id == user_id,
        UserSession.revoked_at.is_(None),
    )
    if keep_session_id is not None:
        stmt = stmt.where(UserSession.session_id != keep_session_id)
    session.execute(stmt.values(revoked_at=now))
