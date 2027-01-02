"""Google sign-in code exchange, ID-token verification, and account matching (#1000)."""

from __future__ import annotations

import hashlib
import hmac
import logging
from dataclasses import dataclass
from typing import Literal
from urllib.error import URLError

import httpx
import jwt
from jwt import PyJWKClient
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.models.user import User

logger = logging.getLogger(__name__)

_GOOGLE_TOKEN_URL = "https://oauth2.googleapis.com/token"
_GOOGLE_JWKS_URL = "https://www.googleapis.com/oauth2/v3/certs"
_GOOGLE_ISSUERS = ["accounts.google.com", "https://accounts.google.com"]

_google_jwks_client: PyJWKClient | None = None


@dataclass(frozen=True)
class GoogleClaims:
    sub: str
    email: str
    authoritative: bool


@dataclass(frozen=True)
class GoogleSignInDecision:
    result: Literal["sign_in", "signup_required"]
    id_token: str
    email: str


class GoogleSignInError(Exception):
    """Domain error mapped to an HTTP status and machine-readable detail code."""

    def __init__(self, status_code: int, code: str) -> None:
        super().__init__(code)
        self.status_code = status_code
        self.code = code


def google_credentials() -> tuple[str, str] | None:
    """Return (client_id, client_secret) when both settings are configured, else None."""
    settings = get_settings()
    client_id = settings.GOOGLE_CLIENT_ID.strip() if settings.GOOGLE_CLIENT_ID else ""
    client_secret = (
        settings.GOOGLE_CLIENT_SECRET.get_secret_value().strip()
        if settings.GOOGLE_CLIENT_SECRET is not None
        else ""
    )
    if not client_id or not client_secret:
        return None
    return client_id, client_secret


def google_redirect_uri() -> str:
    return f"{get_settings().FRONTEND_URL.rstrip('/')}/auth/google/callback"


def reset_google_jwks_client() -> None:
    global _google_jwks_client
    _google_jwks_client = None


def _get_signing_key(token: str) -> object:
    global _google_jwks_client
    if _google_jwks_client is None:
        _google_jwks_client = PyJWKClient(
            _GOOGLE_JWKS_URL,
            cache_jwk_set=True,
            lifespan=600,
        )
    return _google_jwks_client.get_signing_key_from_jwt(token).key


def exchange_code(
    code: str,
    *,
    client_id: str,
    client_secret: str,
    redirect_uri: str,
) -> str:
    """Exchange an authorization code at Google's token endpoint for an ID token."""
    try:
        with httpx.Client(timeout=15.0) as client:
            resp = client.post(
                _GOOGLE_TOKEN_URL,
                data={
                    "code": code,
                    "client_id": client_id,
                    "client_secret": client_secret,
                    "redirect_uri": redirect_uri,
                    "grant_type": "authorization_code",
                },
            )
    except httpx.HTTPError as exc:
        logger.warning("google token exchange transport error")
        raise GoogleSignInError(400, "google_failed") from exc
    if resp.status_code != 200:
        logger.warning("google token exchange rejected status=%s", resp.status_code)
        raise GoogleSignInError(400, "google_failed")
    try:
        body = resp.json()
    except ValueError as exc:
        raise GoogleSignInError(400, "google_failed") from exc
    id_token = body.get("id_token") if isinstance(body, dict) else None
    if not isinstance(id_token, str) or not id_token:
        raise GoogleSignInError(400, "google_failed")
    return id_token


def verify_google_id_token(id_token: str, *, nonce: str, client_id: str) -> GoogleClaims:
    """Verify RS256 signature, issuer, audience, expiry, nonce hash, and email_verified."""
    try:
        key = _get_signing_key(id_token)
        payload = jwt.decode(
            id_token,
            key,  # type: ignore[arg-type]
            algorithms=["RS256"],
            audience=client_id,
            issuer=_GOOGLE_ISSUERS,
            leeway=30,
            options={"require": ["exp", "sub", "iss", "aud", "email", "nonce"]},
        )
    except (jwt.PyJWTError, URLError, TimeoutError, OSError) as exc:
        raise GoogleSignInError(400, "google_failed") from exc

    sub = payload.get("sub")
    raw_email = payload.get("email")
    token_nonce = payload.get("nonce")
    if (
        not isinstance(sub, str)
        or not sub
        or not isinstance(raw_email, str)
        or not raw_email.strip()
        or not isinstance(token_nonce, str)
        or not token_nonce
    ):
        raise GoogleSignInError(400, "google_failed")

    expected_nonce = hashlib.sha256(nonce.encode("utf-8")).hexdigest()
    if not hmac.compare_digest(token_nonce, expected_nonce):
        raise GoogleSignInError(400, "google_failed")

    if payload.get("email_verified") is not True:
        raise GoogleSignInError(409, "google_email_unverified")

    email = raw_email.strip().lower()
    hd = payload.get("hd")
    authoritative = email.endswith("@gmail.com") or (isinstance(hd, str) and bool(hd.strip()))
    return GoogleClaims(sub=sub, email=email, authoritative=authoritative)


def resolve_google_signin(
    session: Session,
    *,
    code: str,
    nonce: str,
    client_id: str,
    client_secret: str,
) -> GoogleSignInDecision:
    """Exchange code, verify ID token, and decide the signin outcome."""
    id_token = exchange_code(
        code,
        client_id=client_id,
        client_secret=client_secret,
        redirect_uri=google_redirect_uri(),
    )
    claims = verify_google_id_token(id_token, nonce=nonce, client_id=client_id)

    by_subject = session.scalar(select(User).where(User.google_subject == claims.sub))
    if by_subject is not None:
        if by_subject.status != "active":
            raise GoogleSignInError(400, "google_failed")
        return GoogleSignInDecision(result="sign_in", id_token=id_token, email=claims.email)

    by_email = session.scalar(select(User).where(User.email == claims.email))
    if by_email is None:
        return GoogleSignInDecision(result="signup_required", id_token=id_token, email=claims.email)
    if by_email.status != "active":
        raise GoogleSignInError(400, "google_failed")
    if by_email.google_subject is not None:
        raise GoogleSignInError(409, "google_other_account")
    if by_email.email_verified_at is not None and claims.authoritative:
        by_email.google_subject = claims.sub
        try:
            session.commit()
        except IntegrityError as exc:
            session.rollback()
            raise GoogleSignInError(400, "google_failed") from exc
        return GoogleSignInDecision(result="sign_in", id_token=id_token, email=claims.email)
    raise GoogleSignInError(409, "google_connect_in_profile")
