"""User-facing auth endpoints. Public signup with optional invitations; login is the Auth provider."""

from __future__ import annotations

import logging
import secrets
import uuid
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel, Field, SecretStr, field_validator
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.database import get_session
from app.core.deps import Principal, current_principal
from app.core.rate_limit import (
    UNAVAILABLE_DETAIL,
    guard_known_invite_token,
    rate_limit_forgot_password,
    rate_limit_google_auth,
    rate_limit_invite_email,
    rate_limit_signup,
)
from app.models.invite import Invite
from app.models.user import User
from app.services import user_activity
from app.services.altcha_challenge import (
    create_forgot_password_challenge,
    create_signup_challenge,
    verify_forgot_password_solution,
    verify_signup_solution,
)
from app.services.auth_provider import (
    AuthProviderError,
    create_auth_user,
    delete_auth_user,
    request_password_reset,
)
from app.services.credit_ledger import grant_signup_credits
from app.services.email_sender import send_ops_alert
from app.services.email_verification import (
    ResendTooSoon,
    VerificationSendFailed,
    create_verification,
)
from app.services.google_sign_in import (
    GoogleSignInError,
    google_credentials,
    resolve_google_signin,
    verify_google_id_token,
)
from app.services.invites import (
    INVITE_REJECTED_MESSAGE,
    InviteRejected,
    hash_invite_token,
    redeem_invite,
    resolve_attribution,
    signup_email_taken,
)
from app.services.window_data import backfill_news_surfaced_before, cold_start_watermark

logger = logging.getLogger(__name__)

router = APIRouter()


@router.get("/invite-email")
def invite_email(
    token: str,
    session: Session = Depends(get_session),
    _: None = Depends(rate_limit_invite_email),
) -> dict[str, str | None]:
    invite = session.scalar(select(Invite).where(Invite.token_hash == hash_invite_token(token)))
    return {"email": invite.email if invite else None}


class SignupRequest(BaseModel):
    invite_token: str | None = None
    altcha: str

    @field_validator("invite_token")
    @classmethod
    def normalize_invite_token(cls, value: str | None) -> str | None:
        return value.strip() or None if value is not None else None

    email: str
    password: SecretStr = Field(min_length=8)
    # Required true, never defaulted (Ring 1-Onboarding.md §2.5) — Literal[True]
    # rejects both an omitted field and an explicit `false` with one 422,
    # instead of a `= True` default that would silently accept an omission.
    tos_accepted: Literal[True]
    # Issue #308: the frontend's selected UI locale, mapped to a bare backend
    # code (en/zh) before it reaches here. Optional + defense-in-depth only
    # — when present and valid, drives users.locale in place of the
    # hardcoded "zh" fallback below; the frontend change means an absent
    # value should not normally happen. Keep in sync with
    # app.models.user.VALID_REPORT_LANGUAGES by hand (Pydantic Literal
    # members must be compile-time).
    locale: Literal["en", "zh", "zh-Hant"] | None = None


class SignupResponse(BaseModel):
    id: uuid.UUID
    email: str


class SignupEmailTaken(Exception):
    """Raised when the normalized email already has an account and the caller handles it."""


def create_account(
    session: Session,
    *,
    email: str,
    password: str,
    locale: str = "en",
    invite_token: str | None = None,
    password_set: bool = True,
    raise_email_taken: bool = False,
    after_flush: Callable[[User], None] | None = None,
) -> User:
    """Create a local user, Auth user, attribution and cold-start watermark in one transaction."""
    new_id = uuid.uuid4()
    sub: str | None = None
    try:
        if invite_token is not None:
            guard_known_invite_token(session, invite_token)
        if signup_email_taken(session, email):
            if raise_email_taken:
                raise SignupEmailTaken(email)
            raise InviteRejected(INVITE_REJECTED_MESSAGE)
        invite_id = (
            redeem_invite(session, invite_token, used_by=new_id, email=email)
            if invite_token is not None
            else None
        )
        sub = create_auth_user(email, password)
        user = User(
            id=new_id,
            auth_provider="supabase",
            auth_subject=sub,
            email=email,
            status="active",
            locale=locale,
            base_currency="USD",
            # No cadence until the user subscribes (issue #595); the plan
            # chosen then sets it.
            report_cadence="none",
            tos_accepted_at=datetime.now(UTC),
            password_set=password_set,
        )
        session.add(user)
        session.flush()
        user.invited_by, user.grand_invited_by = resolve_attribution(
            session, invite_id, email=email, root_id=uuid.UUID(get_settings().ADMIN_ID)
        )
        session.flush()
        backfill_news_surfaced_before(session, new_id, cold_start_watermark(datetime.now(tz=UTC)))
        if after_flush is not None:
            after_flush(user)
        session.commit()
    except SignupEmailTaken:
        session.rollback()
        raise
    except InviteRejected:
        session.rollback()
        # Expected background noise (especially post-#190 rate limiting) — a
        # distinct tag, not a full traceback, so it doesn't drown out the
        # auth_provider_error/integrity_error alerting below (issue #225).
        # The tag lives in the message itself, not `extra=`: app/main.py's
        # logging.basicConfig format string never interpolates extras (no
        # JSON formatter here), so `extra=` would set a LogRecord attribute
        # that never reaches the actual production log line (review, PR
        # #246 round 1).
        logger.info("signup rejected signup_failure_reason=invite_rejected")
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail=INVITE_REJECTED_MESSAGE
        ) from None
    except Exception as exc:
        session.rollback()
        if sub is not None:
            try:
                delete_auth_user(sub)
            except AuthProviderError:
                # Compensation itself failed: the Auth user created above is
                # now a real orphan (no matching `users` row will ever be
                # committed for it) with only this log line as a trace unless
                # someone finds it — issue #225's ops alert closes that gap.
                logger.exception("signup compensation: failed to delete auth user")
                send_ops_alert(
                    subject="[Portfonia] signup compensation failed — orphaned Auth user",
                    body=(
                        f"Auth user sub={sub} email={email} was created during signup, "
                        f"a later step failed ({exc!r}), and the compensating "
                        f"delete_auth_user() call also failed. This account is likely "
                        f"orphaned in Supabase Auth with no matching local users row — "
                        # No local `users` row was ever committed (rollback ran above),
                        # so `sub` — not a `users.id` that never existed — is the only
                        # usable identifier for the orphan-purge path (review, PR #246
                        # round 1: this previously emitted a literal "{id}" f-string
                        # escape, an uncopyable URL).
                        f"clean up via DELETE /admin/users/{sub}?confirm={email} "
                        f"(issue #225 orphan-purge path) or the Supabase Dashboard."
                    ),
                    idempotency_key=f"ops-signup-compensation-{sub}",
                    severity="ALERT",
                )
        if isinstance(exc, AuthProviderError | IntegrityError):
            reason = (
                "auth_provider_error" if isinstance(exc, AuthProviderError) else "integrity_error"
            )
            logger.exception("signup failed signup_failure_reason=%s", reason)
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST, detail=INVITE_REJECTED_MESSAGE
            ) from None
        raise
    return user


def enqueue_account_verification(user_id: uuid.UUID) -> None:
    # §4.1 signup hook (issue #262): enqueue only after create_account commits —
    # a failed enqueue must not destroy the account or fail the signup response.
    from app.tasks.email_verification_tasks import send_account_email_verification_task

    try:
        send_account_email_verification_task.delay(str(user_id))
    except Exception:
        logger.exception(
            "signup: failed to enqueue account-email verification for user %s", user_id
        )


@router.post("/signup", response_model=SignupResponse, status_code=status.HTTP_201_CREATED)
def signup(
    req: SignupRequest,
    request: Request,
    session: Session = Depends(get_session),
) -> SignupResponse:
    """Public registration with an optional invitation. Password is forwarded to the Auth provider
    in memory and is never logged or persisted.
    """
    if not verify_signup_solution(req.altcha):
        raise HTTPException(status_code=400, detail="invalid captcha")
    rate_limit_signup(request)
    email = req.email.strip().lower()
    user = create_account(
        session,
        email=email,
        password=req.password.get_secret_value(),
        locale=req.locale or "en",
        invite_token=req.invite_token,
        password_set=True,
        after_flush=lambda u: user_activity.record(
            session, u.id, "web_signup", user_activity.visitor_detail(request), request
        ),
    )
    enqueue_account_verification(user.id)
    return SignupResponse(id=user.id, email=user.email)


@router.get("/signup/altcha-challenge")
def signup_altcha_challenge() -> dict[str, object]:
    return create_signup_challenge()


class GoogleAuthRequest(BaseModel):
    code: SecretStr = Field(min_length=1)
    nonce: SecretStr = Field(min_length=1)
    intent: Literal["signin"]


class GoogleAuthResponse(BaseModel):
    result: Literal["sign_in", "signup_required"]
    id_token: str
    email: str


class GoogleSignupRequest(BaseModel):
    id_token: SecretStr = Field(min_length=1)
    nonce: SecretStr = Field(min_length=1)
    tos_accepted: Literal[True]
    locale: Literal["en", "zh", "zh-Hant"] | None = None
    invite_token: str | None = None

    @field_validator("invite_token")
    @classmethod
    def normalize_invite_token(cls, value: str | None) -> str | None:
        return value.strip() or None if value is not None else None


@router.post("/google", response_model=GoogleAuthResponse)
def google_auth(
    req: GoogleAuthRequest,
    request: Request,
    session: Session = Depends(get_session),
) -> GoogleAuthResponse:
    creds = google_credentials()
    if creds is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="not found")
    rate_limit_google_auth(request)
    client_id, client_secret = creds
    try:
        decision = resolve_google_signin(
            session,
            code=req.code.get_secret_value(),
            nonce=req.nonce.get_secret_value(),
            client_id=client_id,
            client_secret=client_secret,
        )
    except GoogleSignInError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.code) from None
    return GoogleAuthResponse(
        result=decision.result,
        id_token=decision.id_token,
        email=decision.email,
    )


@router.post(
    "/google/signup",
    response_model=SignupResponse,
    status_code=status.HTTP_201_CREATED,
)
def google_signup(
    req: GoogleSignupRequest,
    request: Request,
    session: Session = Depends(get_session),
) -> SignupResponse:
    creds = google_credentials()
    if creds is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="not found")
    rate_limit_signup(request)
    client_id, _ = creds
    try:
        claims = verify_google_id_token(
            req.id_token.get_secret_value(),
            nonce=req.nonce.get_secret_value(),
            client_id=client_id,
        )
    except GoogleSignInError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.code) from None
    if (
        session.scalar(select(User.id).where(User.google_subject == claims.sub).limit(1))
        is not None
    ):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=INVITE_REJECTED_MESSAGE)

    def _after_flush(user: User) -> None:
        user.google_subject = claims.sub
        if claims.authoritative:
            user.email_verified_at = datetime.now(UTC)
            session.flush()
            grant_signup_credits(session, user)
        detail = {**user_activity.visitor_detail(request), "method": "google"}
        user_activity.record(session, user.id, "web_signup", detail, request)

    user = create_account(
        session,
        email=claims.email,
        password=secrets.token_urlsafe(32),
        locale=req.locale or "en",
        invite_token=req.invite_token,
        password_set=True,
        after_flush=_after_flush,
    )
    if not claims.authoritative:
        enqueue_account_verification(user.id)
    return SignupResponse(id=user.id, email=user.email)


class ForgotPasswordRequest(BaseModel):
    email: str
    # Base64-encoded Altcha v1 solution payload, from the widget's own
    # hidden form field (default field name "altcha").
    altcha: str


class ForgotPasswordResponse(BaseModel):
    # Deliberate deviation from OWASP ASVS enumeration-resistance guidance,
    # confirmed twice by the product owner (issue #231): unlike a stock
    # Supabase resetPasswordForEmail() integration, this response states
    # plainly whether the account exists rather than returning an identical
    # response either way.
    account_found: bool


@router.get("/altcha-challenge")
def altcha_challenge() -> dict[str, object]:
    """Self-hosted Altcha PoW challenge for the /forgot-password widget.

    Stateless: the challenge signs its own expiry, so nothing is written to
    Redis/DB here — verification in forgot_password() below recomputes it
    from the same HMAC key.
    """
    return create_forgot_password_challenge()


@router.post("/forgot-password", response_model=ForgotPasswordResponse)
def forgot_password(
    req: ForgotPasswordRequest,
    request: Request,
    session: Session = Depends(get_session),
) -> ForgotPasswordResponse:
    """Backend-mediated trigger for Supabase's password-recovery email
    (issue #231). Architecture: verify PoW -> rate limit (IP + email) ->
    look up the LOCAL `users` table (Supabase's own /recover response
    cannot be used for existence, it deliberately looks identical either
    way) -> trigger Supabase's mailer only on a match -> respond with the
    real exists/not-exists answer.

    The consumption side (/reset-password) is client-direct to Supabase,
    same as login — no backend involvement, no PoW. See
    docs/mechanisms/identity-and-auth.md's issue #190 section for why this
    trigger endpoint is the one exception to "login/password-reset limiting
    is hosted Auth, not this issue".
    """
    email = req.email.strip().lower()
    if not verify_forgot_password_solution(req.altcha):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="invalid captcha")
    rate_limit_forgot_password(request, email)
    user = session.scalar(select(User).where(User.email == email))
    if user is not None:
        if not user.password_set:
            try:
                create_verification(
                    session, email=user.email, purpose="account_email", user_id=user.id
                )
            except ResendTooSoon:
                pass
            except VerificationSendFailed:
                logger.exception("forgot-password: failed to send account-email confirmation")
                raise HTTPException(
                    status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=UNAVAILABLE_DETAIL
                ) from None
        else:
            try:
                request_password_reset(
                    email, redirect_to=f"{get_settings().FRONTEND_URL}/reset-password"
                )
            except AuthProviderError:
                logger.exception("forgot-password: failed to trigger Supabase reset email")
                raise HTTPException(
                    status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=UNAVAILABLE_DETAIL
                ) from None
    return ForgotPasswordResponse(account_found=user is not None)


class SessionStatusOut(BaseModel):
    advanced: bool
    jade: bool
    remembered: bool


@router.get("/session-status", response_model=SessionStatusOut)
def session_status(principal: Principal = Depends(current_principal)) -> SessionStatusOut:
    """Probe the verified session and its Advanced access, without another query."""
    return SessionStatusOut(
        advanced=principal.advanced, jade=principal.jade, remembered=principal.remembered
    )
