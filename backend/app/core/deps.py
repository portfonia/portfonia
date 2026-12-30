import hashlib
import logging
import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Literal
from uuid import UUID

from fastapi import Depends, Header, HTTPException, Request, status
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.database import get_session
from app.core.idle_activity import is_idle, session_lifetime_expired, touch_activity
from app.core.rate_limit import UNAVAILABLE_DETAIL
from app.core.timezones import ET
from app.models.user import User
from app.models.user_session import UserSession
from app.services import user_activity
from app.services.auth_provider import InvalidAccessToken, verify_access_token
from app.services.subscription import is_advanced, is_jade
from app.services.user_sessions import (
    LAST_SEEN_UPDATE_INTERVAL_SECONDS,
    REMEMBERED_IDLE_DAYS,
    browser_user_agent,
)

logger = logging.getLogger(__name__)


def get_current_user_id() -> UUID:
    """Removed ambient identity. Request identity is `current_principal` only."""
    raise RuntimeError("use Depends(current_principal); get_current_user_id is gone")


@dataclass(frozen=True)
class Principal:
    """The authenticated caller of the current request."""

    user_id: UUID
    email: str | None = None
    locale: str | None = None
    base_currency: str | None = None
    advanced: bool = False
    jade: bool = False
    session_id: str | None = None
    authenticated_at: float | None = None
    remembered: bool = False


def _request_access_token(request: Request) -> str | None:
    """Bearer only until B5 sets a real session cookie (Supabase SSR)."""
    return _bearer_token(request.headers.get("authorization"))


def current_principal(request: Request, session: Session = Depends(get_session)) -> Principal:
    """The one request-scoped entry point for "who is calling".

    Verifies the access token (`Authorization: Bearer`) against the Auth
    provider's JWKS, then looks up `users.auth_subject`. A valid token whose
    `sub` has no `users` row is 401 — never auto-inserted (Ring 1-B §6.5/§6.9).

    Also enforces the 15-minute server-side idle timeout (issue #235):
    a token that is otherwise valid but has had no request in over
    IDLE_TIMEOUT_SECONDS is rejected the same as any other auth failure.
    This is what makes the timeout real — the frontend's own idle timer
    (use-idle-logout.ts) lives only in browser memory and does not survive
    closing the tab, so it cannot revoke anything on its own.

    Also enforces an 8-hour absolute session lifetime cap (issue #236),
    independent of the idle check above: the cap is measured from the token's
    authentication time. Needed because Supabase's own
    session-lifetime control is Pro-tier-only and inert on this project's
    Free plan.
    """
    token = _request_access_token(request)
    if token is None:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="unauthorized")
    try:
        claims = verify_access_token(token)
    except InvalidAccessToken:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail="unauthorized"
        ) from None
    user = session.execute(
        select(User).where(User.auth_subject == claims.sub, User.status == "active")
    ).scalar_one_or_none()
    if user is None:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="unauthorized")
    now = datetime.now(tz=ET)
    session_row = session.scalar(
        select(UserSession).where(UserSession.session_id == claims.session_id)
    )
    if session_row is not None and session_row.revoked_at is not None:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="unauthorized")
    if session_row is not None and session_row.remembered:
        if (now - session_row.last_seen_at) > timedelta(days=REMEMBERED_IDLE_DAYS):
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="unauthorized")
    else:
        if is_idle(user.id, session_id=claims.session_id):
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="unauthorized")
        if session_lifetime_expired(claims.authenticated_at):
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="unauthorized")
    touch_activity(user.id, session_id=claims.session_id)
    principal = Principal(
        user_id=user.id,
        email=user.email,
        locale=user.locale,
        base_currency=user.base_currency,
        advanced=is_advanced(user),
        jade=is_jade(user),
        session_id=claims.session_id,
        authenticated_at=claims.authenticated_at,
        remembered=bool(session_row is not None and session_row.remembered),
    )
    if session_row is None:
        try:
            inserted_id = session.scalar(
                pg_insert(UserSession)
                .values(
                    user_id=user.id,
                    session_id=claims.session_id,
                    signed_in_at=datetime.fromtimestamp(claims.authenticated_at, tz=ET),
                    last_seen_at=now,
                    remembered=False,
                    user_agent=browser_user_agent(request),
                )
                .on_conflict_do_nothing(index_elements=["session_id"])
                .returning(UserSession.id)
            )
            if inserted_id is not None:
                user.last_login_at = now
                visitor_id = user_activity.extract_visitor_id(request)
                login_detail: dict[str, object] | None = (
                    {"visitor_id": visitor_id} if visitor_id is not None else None
                )
                user_activity.record(
                    session, user.id, "login", detail=login_detail, request=request
                )
            session.commit()
        except Exception:
            logger.error("Session registration commit failed")
            session.rollback()
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail=UNAVAILABLE_DETAIL,
            ) from None
    else:
        changed = False
        if (now - session_row.last_seen_at) > timedelta(seconds=LAST_SEEN_UPDATE_INTERVAL_SECONDS):
            session_row.last_seen_at = now
            changed = True
        if session_row.user_agent is None:
            ua = browser_user_agent(request)
            if ua is not None:
                session_row.user_agent = ua
                changed = True
        if changed:
            try:
                session.commit()
            except Exception:
                logger.error("Session metadata commit failed")
                session.rollback()
    return principal


def _bearer_token(authorization: str | None) -> str | None:
    if authorization is None:
        return None
    scheme, _, token = authorization.partition(" ")
    if scheme.lower() != "bearer" or not token:
        return None
    return token


def _digest(value: str) -> bytes:
    """Fixed-length digest for comparison, not a security-hardening hash.

    `secrets.compare_digest` requires ASCII-only when given two `str`s and
    raises `TypeError` otherwise — a crafted `Authorization` header with a
    non-ASCII byte would turn into an unhandled 500 (PR #177 review round 2).
    `str.encode("utf-8")` never raises, and `bytes` vs `bytes` has no such
    restriction, so hashing first closes that off entirely. It also fixes
    every digest at 32 bytes regardless of input length, closing the
    `any()`-short-circuit / length timing side-channel below.
    """
    return hashlib.sha256(value.encode("utf-8")).digest()


OpsTier = Literal["standard", "elevated", "admin"]
OPS_TIER_ORDER: dict[OpsTier, int] = {"standard": 0, "elevated": 1, "admin": 2}


@dataclass(frozen=True)
class OpsCaller:
    name: str | None
    tier: OpsTier


def require_ops_token(request: Request, authorization: str | None = Header(default=None)) -> None:
    """Bearer <ADMIN_API_TOKEN>. Completely independent of current_principal —
    queries no table, doesn't care whether the user system exists or is
    healthy (Ring 1-B design doc §4.3: the ops channel must still work when
    the login system is what's broken).

    A missing/malformed header raises 401 here rather than letting FastAPI's
    own required-Header validation produce a 422 — the B2 acceptance
    criteria treat "no token" as an auth failure, not a request-shape error.
    """
    settings = get_settings()
    provided = _bearer_token(authorization)
    if provided is None:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="missing ops token")

    candidates = [(settings.ADMIN_API_TOKEN.get_secret_value(), OpsCaller(None, "admin"))]
    if settings.ADMIN_API_TOKEN_PREV is not None:
        candidates.append(
            (settings.ADMIN_API_TOKEN_PREV.get_secret_value(), OpsCaller(None, "admin"))
        )
    candidates.extend(
        (token, OpsCaller(name, tier)) for name, tier, token in settings.ops_agent_tokens
    )

    # Every candidate is compared unconditionally (no `any()` short-circuit) —
    # matching the primary token must take exactly as long as matching _PREV
    # or matching nothing, or the timing itself would reveal which candidate
    # matched during a rotation window (PR #177 review round 2).
    provided_digest = _digest(provided)
    matched: OpsCaller | None = None
    for candidate, caller in candidates:
        if secrets.compare_digest(provided_digest, _digest(candidate)) and matched is None:
            matched = caller

    if matched is None:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="invalid ops token")
    request.state.ops_caller = matched
