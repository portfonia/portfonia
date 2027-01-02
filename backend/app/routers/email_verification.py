"""Public confirm-flow endpoints for the generic email-verification
mechanism (Ring 1-Email Validation design doc, issue #260).

Unauthenticated by design — the token itself is the credential, same as
this project's own /reset-password precedent (client-direct to Supabase, no
session). No rate limiting is wired here yet:
the only caller that can CREATE a record is the Ops API (already gated by
ADMIN_API_TOKEN — see app/routers/admin.py), so there is no untrusted-facing
surface yet that could flood this router with garbage tokens to guess
against (the token is 128 bits regardless).
"""

from __future__ import annotations

import logging
import uuid
from datetime import datetime
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel, Field, SecretStr
from sqlalchemy.orm import Session

from app.core.database import get_session
from app.core.deps import Principal, current_principal
from app.core.rate_limit import UNAVAILABLE_DETAIL, rate_limit_enforce_resend_verification
from app.models.email_verification import EmailVerification
from app.models.user import User
from app.services import user_activity
from app.services.altcha_challenge import create_email_verification_challenge
from app.services.auth_provider import AuthProviderError
from app.services.email_verification import (
    PasswordRequired,
    ResendTooSoon,
    VerificationRejected,
    VerificationSendFailed,
    confirm_verification,
    create_verification,
    get_verification_status,
)

logger = logging.getLogger(__name__)

router = APIRouter()


@router.get("/altcha-challenge")
def altcha_challenge() -> dict[str, object]:
    """Self-hosted Altcha PoW challenge for the /verify-email page's widget.
    Stateless, same design as GET /auth/altcha-challenge."""
    return create_email_verification_challenge()


class StatusResponse(BaseModel):
    found: bool
    status: str | None
    email: str | None
    needs_password: bool = False
    becomes_account_email: bool = False


@router.get("/status", response_model=StatusResponse)
def status_lookup(token: str, session: Session = Depends(get_session)) -> StatusResponse:
    """Inert lookup for the confirm page's initial render (design doc §3.3
    step 2) — never writes. `found=False` covers both "no such token" and
    "malformed token"; the page renders the same generic message either way.
    """
    result = get_verification_status(session, token=token)
    return StatusResponse(
        found=result.found,
        status=result.status,
        email=result.email,
        needs_password=result.needs_password,
        becomes_account_email=result.becomes_account_email,
    )


class ConfirmRequest(BaseModel):
    token: str
    altcha: str
    password: SecretStr | None = Field(default=None, min_length=8)


class ConfirmResponse(BaseModel):
    email: str


@router.post("/confirm", response_model=ConfirmResponse)
def confirm(
    req: ConfirmRequest, request: Request, session: Session = Depends(get_session)
) -> ConfirmResponse:
    """The one state-changing step (design doc §3.3 step 4). Any failure
    (bad token, expired, already used, failed Altcha) returns the same 400
    detail — never distinguishes which check failed."""
    try:
        record = confirm_verification(
            session,
            token=req.token,
            altcha_payload=req.altcha,
            password=req.password.get_secret_value() if req.password is not None else None,
        )
    except PasswordRequired:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="password_required"
        ) from None
    except AuthProviderError:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=UNAVAILABLE_DETAIL
        ) from None
    except VerificationRejected as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from None
    user_activity.record(
        session, record.user_id, "email", {"action": "verified", "purpose": record.purpose}, request
    )
    try:
        session.commit()
    except Exception:
        logger.error("Account activity commit failed")
        session.rollback()
    return ConfirmResponse(email=record.email)


class ResendResponse(BaseModel):
    """Narrow create-ack shape, same as the Ops POST — never the plaintext
    token. The id is the NEW record's: resend supersedes the old row, so
    the requested id is no longer the live one (Profile Page.md §8.4 — the
    frontend re-fetches GET /me rather than patching the old id)."""

    id: uuid.UUID
    status: str
    expires_at: datetime


@router.post("/{verification_id}/resend", response_model=ResendResponse)
def resend_verification(
    verification_id: uuid.UUID,
    session: Session = Depends(get_session),
    principal: Principal = Depends(current_principal),
) -> ResendResponse:
    """Resend the caller's own pending/undeliverable verification email
    (issue #262, Ring 1-Profile Page.md §8.3). Ownership and status are
    checked first; anything else — missing, someone else's, terminal
    status, unbound ops_manual — is the same 404, never 403: the response
    must not reveal that an id exists but belongs to someone else.

    Rate limiting lives HERE, not in create_verification: the Redis
    per-user + per-address buckets guard this untrusted-facing session
    endpoint, while the shared service's own 60s data-driven cooldown
    keeps serving the ADMIN_API_TOKEN-gated Ops path unchanged — two
    call surfaces, two different abuse profiles, deliberately separate
    mechanisms (Profile Page.md §8.3)."""
    record = session.get(EmailVerification, verification_id)
    if (
        record is None
        or record.user_id != principal.user_id
        or record.purpose not in ("account_email", "new_account_email")
        or record.status not in ("pending", "undeliverable")
    ):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="verification not found")

    rate_limit_enforce_resend_verification(user_id=str(principal.user_id), email=record.email)

    try:
        new_record = create_verification(
            session, email=record.email, purpose=record.purpose, user_id=principal.user_id
        )
    except ResendTooSoon:
        # Scope-accurate wording (PR #263 review, mirroring the Ops router's
        # round-4 fix): this endpoint's calls are always bound, so the
        # cooldown scope is (user_id, purpose), not the address — a prior
        # send to a DIFFERENT address for the same user+purpose also trips.
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="a verification for this user and purpose was already sent less than 60s ago",
        ) from None
    except VerificationSendFailed:
        # Nothing local was touched (send-first ordering) — safe to retry.
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="failed to send the verification email; no local data was touched, retry",
        ) from None
    return ResendResponse(
        id=new_record.id, status=new_record.status, expires_at=new_record.expires_at
    )


class CreateVerificationRequest(BaseModel):
    """Self-service verification for the caller's own account email (issue
    #289, updated #979). Backup email uses POST /me/backup-email."""

    purpose: Literal["account_email"]


@router.post("", response_model=ResendResponse)
def create_verification_for_self(
    req: CreateVerificationRequest,
    session: Session = Depends(get_session),
    principal: Principal = Depends(current_principal),
) -> ResendResponse:
    """Start a fresh verification for the caller's own account email
    (`users.email`). Backup email verification is handled by
    `POST /me/backup-email` (#979)."""
    user = session.get(User, principal.user_id)
    if user is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="user not found")
    email = user.email

    rate_limit_enforce_resend_verification(user_id=str(principal.user_id), email=email)

    try:
        new_record = create_verification(
            session, email=email, purpose=req.purpose, user_id=principal.user_id
        )
    except ResendTooSoon:
        # Same scope-accurate wording as the resend endpoint (PR #263
        # review): this endpoint's calls are always bound, so the cooldown
        # scope is (user_id, purpose), not the address.
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="a verification for this user and purpose was already sent less than 60s ago",
        ) from None
    except VerificationSendFailed:
        # Nothing local was touched (send-first ordering) — safe to retry.
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="failed to send the verification email; no local data was touched, retry",
        ) from None
    return ResendResponse(
        id=new_record.id, status=new_record.status, expires_at=new_record.expires_at
    )
