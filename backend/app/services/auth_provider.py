"""Auth-provider adapter. Business code talks to this module, not to a vendor SDK.

Ring 1-B design.md §6.5 / Concept §10: wrap the hosted Auth API so the provider
is replaceable. Token verification uses the project's JWKS (asymmetric ES256 /
RS256) — not the legacy HS256 JWT secret, which new Supabase projects have
not used as the default since 2025-10-01.
"""

from __future__ import annotations

import contextlib
import logging
from dataclasses import dataclass
from urllib.error import URLError

import httpx
import jwt
from jwt import PyJWKClient

from app.core.config import get_settings

logger = logging.getLogger(__name__)

_jwks_client: PyJWKClient | None = None


@dataclass(frozen=True)
class AccessTokenClaims:
    sub: str
    session_id: str
    authenticated_at: float
    email: str | None = None
    passkey_at: float | None = None


class InvalidAccessToken(Exception):
    """Signature, issuer, audience, expiry, or role check failed."""


class AuthProviderError(Exception):
    """The Auth provider rejected an admin operation."""


def _issuer() -> str:
    return f"{get_settings().SUPABASE_URL.rstrip('/')}/auth/v1"


def _jwks() -> PyJWKClient:
    global _jwks_client
    if _jwks_client is None:
        _jwks_client = PyJWKClient(
            f"{_issuer()}/.well-known/jwks.json",
            cache_jwk_set=True,
            lifespan=600,
        )
    return _jwks_client


def reset_jwks_client() -> None:
    """Drop the cached JWKS client (tests / settings reload)."""
    global _jwks_client
    _jwks_client = None


def verify_access_token(token: str) -> AccessTokenClaims:
    """Verify a user access token locally against the project's JWKS.

    Rejects HS256 (legacy shared secret) by allowing only ES256/RS256.
    Rejects `anon` / `service_role` tokens — those are not a user identity.
    `session_id` is required (PR #240 review round 3, blacktomb42): it's a
    load-bearing input to idle_activity.py's per-session Redis key, not
    just informational, so a token that somehow lacks it must 401 here
    rather than let a session-scoped idle check silently degrade.
    `amr` is also required: its earliest numeric timestamp supplies the
    authentication time for the absolute session lifetime cap.
    """
    try:
        signing_key = _jwks().get_signing_key_from_jwt(token)
        payload = jwt.decode(
            token,
            signing_key.key,
            algorithms=["ES256", "RS256"],
            audience="authenticated",
            issuer=_issuer(),
            leeway=30,
            options={"require": ["exp", "sub", "iss", "aud", "session_id"]},
        )
    except (jwt.PyJWTError, URLError, TimeoutError, OSError) as exc:
        raise InvalidAccessToken("invalid token") from exc
    if payload.get("role") != "authenticated":
        raise InvalidAccessToken("invalid token")
    sub = payload.get("sub")
    if not isinstance(sub, str) or not sub:
        raise InvalidAccessToken("invalid token")
    session_id = payload.get("session_id")
    if not isinstance(session_id, str) or not session_id:
        raise InvalidAccessToken("invalid token")
    amr = payload.get("amr")
    if not isinstance(amr, list):
        raise InvalidAccessToken("invalid token")
    timestamps = [
        entry["timestamp"]
        for entry in amr
        if isinstance(entry, dict)
        and isinstance(entry.get("timestamp"), (int, float))
        and not isinstance(entry["timestamp"], bool)
    ]
    if not timestamps:
        raise InvalidAccessToken("invalid token")
    authenticated_at = float(min(timestamps))
    passkey_timestamps = [
        entry["timestamp"]
        for entry in amr
        if isinstance(entry, dict)
        and entry.get("method") == "passkey"
        and isinstance(entry.get("timestamp"), (int, float))
        and not isinstance(entry["timestamp"], bool)
    ]
    passkey_at = float(max(passkey_timestamps)) if passkey_timestamps else None
    email = payload.get("email")
    return AccessTokenClaims(
        sub=sub,
        email=email if isinstance(email, str) else None,
        session_id=session_id,
        authenticated_at=authenticated_at,
        passkey_at=passkey_at,
    )


def _admin_headers() -> dict[str, str]:
    """Headers for GoTrue admin endpoints.

    Legacy `service_role` keys are JWTs and go on both `apikey` and
    `Authorization: Bearer`. New-project secret keys (`sb_secret_...`) are
    opaque; sending them as Bearer is rejected as Invalid JWT. Those go on
    `apikey` only (Supabase API keys docs, 2026).
    """
    key = get_settings().SUPABASE_SERVICE_ROLE_KEY.get_secret_value()
    headers = {
        "apikey": key,
        "Content-Type": "application/json",
    }
    if not key.startswith("sb_"):
        headers["Authorization"] = f"Bearer {key}"
    return headers


def create_auth_user(email: str, password: str) -> str:
    """Create a confirmed Auth user via the service-role admin API. Returns sub."""
    url = f"{_issuer()}/admin/users"
    try:
        with httpx.Client(timeout=15.0) as client:
            resp = client.post(
                url,
                headers=_admin_headers(),
                json={"email": email, "password": password, "email_confirm": True},
            )
    except httpx.HTTPError as exc:
        raise AuthProviderError("create_user failed") from exc
    if resp.status_code not in (200, 201):
        logger.error("auth provider create_user failed status=%s", resp.status_code)
        raise AuthProviderError("create_user failed")
    try:
        user_id = resp.json().get("id")
    except ValueError as exc:
        raise AuthProviderError("create_user missing id") from exc
    if not isinstance(user_id, str) or not user_id:
        raise AuthProviderError("create_user missing id")
    return user_id


def request_password_reset(email: str, redirect_to: str) -> None:
    """Trigger Supabase's own password-recovery email (issue #231).

    Equivalent to the client-side supabase-js `resetPasswordForEmail()`, but
    called server-side so the trigger is gated by our own Altcha PoW +
    Redis rate limit (see app/routers/auth.py's forgot_password endpoint) —
    calling this directly from the browser would bypass both. Uses the anon
    key, not the service-role key: this is the same privilege level as the
    client SDK method it replaces, not an admin operation, and Supabase's
    `/recover` endpoint deliberately returns an identical response whether
    or not the account exists (its own anti-enumeration behavior) — the
    exists/not-exists distinction this endpoint's caller needs comes from
    the local `users` table lookup that happens before this is ever called,
    not from this call's response.
    """
    url = f"{_issuer()}/recover"
    try:
        with httpx.Client(timeout=15.0) as client:
            resp = client.post(
                url,
                params={"redirect_to": redirect_to},
                headers={
                    "apikey": get_settings().SUPABASE_ANON_KEY.get_secret_value(),
                    "Content-Type": "application/json",
                },
                json={"email": email},
            )
    except httpx.HTTPError as exc:
        raise AuthProviderError("password reset trigger failed") from exc
    if resp.status_code not in (200, 204):
        logger.error("auth provider password reset trigger failed status=%s", resp.status_code)
        raise AuthProviderError("password reset trigger failed")


def set_auth_password(sub: str, password: str) -> None:
    """Set an Auth user's password via the service-role admin API (#932)."""
    url = f"{_issuer()}/admin/users/{sub}"
    try:
        with httpx.Client(timeout=15.0) as client:
            resp = client.put(
                url,
                headers=_admin_headers(),
                json={"password": password},
            )
    except httpx.HTTPError as exc:
        raise AuthProviderError("set_password failed") from exc
    if resp.status_code not in (200, 204):
        logger.error("auth provider set_password failed status=%s", resp.status_code)
        raise AuthProviderError("set_password failed")


def set_auth_email(sub: str, email: str) -> None:
    """Set an Auth user's confirmed email via the service-role admin API (#999)."""
    url = f"{_issuer()}/admin/users/{sub}"
    try:
        with httpx.Client(timeout=15.0) as client:
            resp = client.put(
                url,
                headers=_admin_headers(),
                json={"email": email, "email_confirm": True},
            )
    except httpx.HTTPError as exc:
        raise AuthProviderError("set_email failed") from exc
    if resp.status_code not in (200, 204):
        logger.error("auth provider set_email failed status=%s", resp.status_code)
        raise AuthProviderError("set_email failed")


def verify_user_password(email: str, password: str) -> bool:
    """Verify an account's password via GoTrue's password grant and revoke the created session.

    Returns True on 200, False on 400 (wrong password), and raises AuthProviderError
    on network or other HTTP failures. Never logs the password or returned token.
    """
    anon_key = get_settings().SUPABASE_ANON_KEY.get_secret_value()
    url = f"{_issuer()}/token"
    try:
        with httpx.Client(timeout=15.0) as client:
            resp = client.post(
                url,
                params={"grant_type": "password"},
                headers={"apikey": anon_key, "Content-Type": "application/json"},
                json={"email": email, "password": password},
            )
            if resp.status_code == 400:
                return False
            if resp.status_code != 200:
                logger.error("auth provider verify_password failed status=%s", resp.status_code)
                raise AuthProviderError("verify_password failed")
            access_token: object = None
            try:
                body = resp.json()
                if isinstance(body, dict):
                    access_token = body.get("access_token")
            except ValueError:
                access_token = None
            if isinstance(access_token, str) and access_token:
                with contextlib.suppress(httpx.HTTPError):
                    client.post(
                        f"{_issuer()}/logout",
                        params={"scope": "local"},
                        headers={
                            "apikey": anon_key,
                            "Authorization": f"Bearer {access_token}",
                        },
                    )
            return True
    except httpx.HTTPError as exc:
        raise AuthProviderError("verify_password failed") from exc


def delete_auth_user(sub: str) -> bool:
    """Compensation for a signup that created the Auth user then failed to
    commit; also the Auth-side half of the admin purge endpoint (issue #225).

    Returns True if an Auth user was found and deleted, False if there was
    nothing to delete (404 is idempotent success, not an error — the caller
    may be retrying after a previous partial failure).
    """
    url = f"{_issuer()}/admin/users/{sub}"
    try:
        with httpx.Client(timeout=15.0) as client:
            resp = client.delete(url, headers=_admin_headers())
    except httpx.HTTPError as exc:
        raise AuthProviderError("delete_user failed") from exc
    if resp.status_code == 404:
        return False
    if resp.status_code not in (200, 204):
        logger.error("auth provider delete_user failed status=%s", resp.status_code)
        raise AuthProviderError("delete_user failed")
    return True


@dataclass(frozen=True)
class AuthUserInfo:
    id: str
    email: str


def get_auth_user(sub: str) -> AuthUserInfo | None:
    """Look up one Auth user by id (issue #225 orphan-purge path: a local
    `users` row is already gone but the matching Supabase Auth account
    remains). Returns None on 404 — no such Auth user, not an error."""
    url = f"{_issuer()}/admin/users/{sub}"
    try:
        with httpx.Client(timeout=15.0) as client:
            resp = client.get(url, headers=_admin_headers())
    except httpx.HTTPError as exc:
        raise AuthProviderError("get_user failed") from exc
    if resp.status_code == 404:
        return None
    if resp.status_code != 200:
        logger.error("auth provider get_user failed status=%s", resp.status_code)
        raise AuthProviderError("get_user failed")
    try:
        data = resp.json()
    except ValueError as exc:
        raise AuthProviderError("get_user malformed response") from exc
    if not isinstance(data, dict):
        raise AuthProviderError("get_user malformed response")
    email = data.get("email")
    if not isinstance(email, str) or not email:
        raise AuthProviderError("get_user missing email")
    return AuthUserInfo(id=sub, email=email)


def get_auth_user_by_email(email: str) -> AuthUserInfo | None:
    """Look up one Auth user by email (issue #274: the by-email purge
    route's orphan path — the local `users` row is already gone but the
    matching Supabase Auth account remains, and the caller only has the
    email).

    GoTrue's admin users-list endpoint does NOT filter by email: it ignores
    an `email` query param and returns the audience paginated by
    `page`/`per_page` (default sort created_at desc). The only narrowing
    it supports is the `filter` substring param (`email LIKE %filter%` or
    full_name ILIKE). So this helper passes the caller's normalized
    address as `filter`, pages through every match, and returns only a
    user whose stored email normalizes (strip+lowercase) to exactly the
    query address — never the first row of an unfiltered page. Returns
    None when no Auth user has this email — not an error."""
    url = f"{_issuer()}/admin/users"
    normalized = email.strip().lower()
    page = 1
    per_page = 200
    while True:
        try:
            with httpx.Client(timeout=15.0) as client:
                resp = client.get(
                    url,
                    headers=_admin_headers(),
                    params={"filter": email, "page": page, "per_page": per_page},
                )
        except httpx.HTTPError as exc:
            raise AuthProviderError("get_user_by_email failed") from exc
        if resp.status_code == 404:
            return None
        if resp.status_code != 200:
            logger.error("auth provider get_user_by_email failed status=%s", resp.status_code)
            raise AuthProviderError("get_user_by_email failed")
        try:
            data = resp.json()
        except ValueError as exc:
            raise AuthProviderError("get_user_by_email malformed response") from exc
        if not isinstance(data, dict):
            raise AuthProviderError("get_user_by_email malformed response")
        users = data.get("users")
        if not isinstance(users, list):
            raise AuthProviderError("get_user_by_email malformed response")
        for user in users:
            if not isinstance(user, dict):
                raise AuthProviderError("get_user_by_email malformed response")
            user_id = user.get("id")
            found_email = user.get("email")
            if not isinstance(user_id, str) or not user_id:
                raise AuthProviderError("get_user_by_email malformed response")
            if not isinstance(found_email, str) or not found_email:
                raise AuthProviderError("get_user_by_email missing email")
            if found_email.strip().lower() == normalized:
                return AuthUserInfo(id=user_id, email=found_email)
        if len(users) < per_page:
            return None
        page += 1
