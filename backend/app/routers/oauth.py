"""OAuth 2.1 authorization server and MCP consent endpoints (#927)."""

from __future__ import annotations

import base64
import hashlib
import hmac
import re
import secrets
import unicodedata
from datetime import UTC, datetime, timedelta
from typing import Literal, cast
from urllib.parse import unquote_plus, urlencode, urlsplit
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse, RedirectResponse
from pydantic import BaseModel
from sqlalchemy import select, update
from sqlalchemy.engine import CursorResult
from sqlalchemy.orm import Session
from starlette.datastructures import FormData

from app.core.config import get_settings
from app.core.database import get_session
from app.core.deps import Principal, current_principal
from app.core.rate_limit import _enforce_ip, client_id_from_request
from app.models.oauth import OAUTH_AUTH_METHODS, OAuthClient, OAuthRequest
from app.models.user import User
from app.services import api_tokens, user_activity
from app.services.api_tokens import active_token_count, new_token, now_et

public_router = APIRouter()
consent_router = APIRouter(dependencies=[Depends(current_principal)])

_REGISTER_IP_HOUR_LIMIT = 60
_AUTHORIZE_IP_HOUR_LIMIT = 120
_HOUR_TTL = 3600
_MAX_STATE_LEN = 8192
_LOCALHOST_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})
# ASCII letters, digits, hyphens and dots only: Python and browsers can disagree
# about where the host ends for characters such as a backslash, and the consent
# page shows this host. Internationalized names arrive in their xn-- form.
_HOST_RE = re.compile(r"[a-z0-9](?:[a-z0-9.-]*[a-z0-9])?")
_CODE_CHALLENGE_RE = re.compile(r"^[A-Za-z0-9_-]{43}$")
_CODE_VERIFIER_RE = re.compile(r"^[A-Za-z0-9._~-]{43,128}$")


def _now_utc() -> datetime:
    return datetime.now(UTC)


def api_base_url() -> str:
    return get_settings().APP_BASE_URL.rstrip("/")


def web_base_url() -> str:
    return get_settings().FRONTEND_URL.rstrip("/")


def mcp_resource_url() -> str:
    return f"{api_base_url()}/mcp"


def _oauth_error(status_code: int, error: str, description: str | None = None) -> JSONResponse:
    body: dict[str, str] = {"error": error}
    if description is not None:
        body["error_description"] = description
    return JSONResponse(
        status_code=status_code, content=body, headers={"Cache-Control": "no-store"}
    )


def _hash_secret(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _validate_redirect_uri(uri: str) -> bool:
    if not uri or len(uri) > 2048:
        return False
    if "#" in uri or "\\" in uri:
        return False
    if any(ch.isspace() or unicodedata.category(ch).startswith("C") for ch in uri):
        return False
    try:
        parsed = urlsplit(uri)
        port = parsed.port
    except ValueError:
        return False
    if parsed.username is not None or parsed.password is not None:
        return False
    if port is not None and not (1 <= port <= 65535):
        return False
    hostname = parsed.hostname
    if not hostname:
        return False
    scheme = parsed.scheme.lower()
    if scheme == "https":
        return _HOST_RE.fullmatch(hostname) is not None
    if scheme == "http":
        return hostname in _LOCALHOST_HOSTS
    return False


def _redirect_uri_matches(registered_uris: list[str], candidate: str) -> bool:
    if not _validate_redirect_uri(candidate):
        return False
    if candidate in registered_uris:
        return True
    cand = urlsplit(candidate)
    if cand.scheme.lower() != "http" or cand.hostname not in _LOCALHOST_HOSTS:
        return False
    for registered in registered_uris:
        if not _validate_redirect_uri(registered):
            continue
        reg = urlsplit(registered)
        if (
            reg.scheme.lower() == "http"
            and reg.hostname == cand.hostname
            and reg.path == cand.path
            and reg.query == cand.query
        ):
            return True
    return False


def _sanitize_client_name(raw_name: object, first_redirect_uri: str) -> str:
    if isinstance(raw_name, str):
        filtered = "".join(
            " " if ch.isspace() else ch
            for ch in raw_name
            if ch.isspace() or not unicodedata.category(ch).startswith("C")
        )
        collapsed = " ".join(filtered.split())
        if collapsed:
            return collapsed[:50]
    parsed = urlsplit(first_redirect_uri)
    return (parsed.hostname or "agent")[:50]


def _append_query(uri: str, params: dict[str, str | None]) -> str:
    encoded = urlencode({k: v for k, v in params.items() if v is not None})
    if not encoded:
        return uri
    sep = "&" if "?" in uri else "?"
    return f"{uri}{sep}{encoded}"


def _matches_mcp_resource(resource: str) -> bool:
    expected = mcp_resource_url()
    return resource in (expected, f"{expected}/")


def _parse_uuid(value: str | None) -> UUID | None:
    if not value or "\x00" in value:
        return None
    try:
        return UUID(value)
    except ValueError:
        return None


async def _read_json_body(request: Request) -> object:
    try:
        return await request.json()
    except Exception:
        return None


async def _read_form_body(request: Request) -> FormData | None:
    try:
        return await request.form()
    except Exception:
        return None


@public_router.get("/.well-known/oauth-protected-resource")
@public_router.get("/.well-known/oauth-protected-resource/mcp")
def protected_resource_metadata() -> dict[str, object]:
    api = api_base_url()
    return {
        "resource": f"{api}/mcp",
        "authorization_servers": [api],
        "bearer_methods_supported": ["header"],
        "scopes_supported": ["holdings"],
    }


@public_router.get("/.well-known/oauth-authorization-server")
def authorization_server_metadata() -> dict[str, object]:
    api = api_base_url()
    return {
        "issuer": api,
        "authorization_endpoint": f"{api}/oauth/authorize",
        "token_endpoint": f"{api}/oauth/token",
        "registration_endpoint": f"{api}/oauth/register",
        "revocation_endpoint": f"{api}/oauth/revoke",
        "response_types_supported": ["code"],
        "grant_types_supported": ["authorization_code"],
        "code_challenge_methods_supported": ["S256"],
        "token_endpoint_auth_methods_supported": list(OAUTH_AUTH_METHODS),
        "scopes_supported": ["holdings"],
        "authorization_response_iss_parameter_supported": True,
    }


@public_router.post("/oauth/register")
def register_client(
    request: Request,
    payload: object = Depends(_read_json_body),
    session: Session = Depends(get_session),
) -> JSONResponse:
    _enforce_ip(
        "rl:oauth_register:ip",
        client_id_from_request(request),
        ((_REGISTER_IP_HOUR_LIMIT, _HOUR_TTL),),
        scope="oauth-register",
    )
    if payload is None:
        return _oauth_error(400, "invalid_client_metadata", "Invalid JSON body.")
    if not isinstance(payload, dict):
        return _oauth_error(400, "invalid_client_metadata", "Expected a JSON object.")

    raw_uris = payload.get("redirect_uris")
    if (
        not isinstance(raw_uris, list)
        or not (1 <= len(raw_uris) <= 10)
        or not all(isinstance(u, str) for u in raw_uris)
    ):
        return _oauth_error(
            400, "invalid_client_metadata", "redirect_uris must be a list of 1 to 10 strings."
        )
    redirect_uris: list[str] = list(raw_uris)
    for uri in redirect_uris:
        if not _validate_redirect_uri(uri):
            return _oauth_error(400, "invalid_redirect_uri", "Disallowed redirect_uri.")

    auth_method = payload.get("token_endpoint_auth_method", "client_secret_basic")
    if not isinstance(auth_method, str) or auth_method not in OAUTH_AUTH_METHODS:
        return _oauth_error(
            400, "invalid_client_metadata", "Unsupported token_endpoint_auth_method."
        )

    client_name = _sanitize_client_name(payload.get("client_name"), redirect_uris[0])
    client_secret: str | None = None
    secret_hash: str | None = None
    if auth_method != "none":
        client_secret = secrets.token_urlsafe(32)
        secret_hash = _hash_secret(client_secret)

    now = _now_utc()
    client = OAuthClient(
        client_name=client_name,
        redirect_uris=redirect_uris,
        auth_method=auth_method,
        secret_hash=secret_hash,
        created_at=now,
    )
    session.add(client)
    session.commit()

    response_body: dict[str, object] = {
        "client_id": str(client.client_id),
        "client_id_issued_at": int(now.timestamp()),
        "client_name": client.client_name,
        "redirect_uris": client.redirect_uris,
        "token_endpoint_auth_method": client.auth_method,
        "grant_types": ["authorization_code"],
        "response_types": ["code"],
    }
    if client_secret is not None:
        response_body["client_secret"] = client_secret
        response_body["client_secret_expires_at"] = 0
    return JSONResponse(
        status_code=201,
        content=response_body,
        headers={"Cache-Control": "no-store"},
    )


@public_router.get("/oauth/authorize", response_model=None)
def authorize(
    request: Request,
    client_id: str | None = None,
    redirect_uri: str | None = None,
    response_type: str | None = None,
    code_challenge: str | None = None,
    code_challenge_method: str | None = None,
    state: str | None = None,
    resource: str | None = None,
    session: Session = Depends(get_session),
) -> JSONResponse | RedirectResponse:
    _enforce_ip(
        "rl:oauth_authorize:ip",
        client_id_from_request(request),
        ((_AUTHORIZE_IP_HOUR_LIMIT, _HOUR_TTL),),
        scope="oauth-authorize",
    )
    parsed_client_id = _parse_uuid(client_id)
    if parsed_client_id is None or not redirect_uri:
        return _oauth_error(400, "invalid_request", "Unknown client or redirect_uri.")
    # A key-share lock keeps the daily cleanup from deleting this client before
    # the request row that references it is stored.
    client = session.scalar(
        select(OAuthClient)
        .where(OAuthClient.client_id == parsed_client_id)
        .with_for_update(read=True, key_share=True)
    )
    if client is None or not _redirect_uri_matches(client.redirect_uris, redirect_uri):
        return _oauth_error(400, "invalid_request", "Unknown client or redirect_uri.")

    api = api_base_url()

    def _redirect_err(error: str) -> RedirectResponse:
        safe_state = state if state is not None and "\x00" not in state else None
        return RedirectResponse(
            url=_append_query(redirect_uri, {"error": error, "state": safe_state, "iss": api}),
            status_code=302,
            headers={"Cache-Control": "no-store"},
        )

    if state is not None and (len(state) > _MAX_STATE_LEN or "\x00" in state):
        return _redirect_err("invalid_request")
    if response_type != "code":
        return _redirect_err("unsupported_response_type")
    if (
        not code_challenge
        or code_challenge_method != "S256"
        or _CODE_CHALLENGE_RE.fullmatch(code_challenge) is None
    ):
        return _redirect_err("invalid_request")
    if resource is not None and not _matches_mcp_resource(resource):
        return _redirect_err("invalid_target")

    now = _now_utc()
    request_id = uuid4()
    oauth_req = OAuthRequest(
        id=request_id,
        client_id=client.client_id,
        redirect_uri=redirect_uri,
        state=state,
        code_challenge=code_challenge,
        created_at=now,
        expires_at=now + timedelta(minutes=60),
    )
    session.add(oauth_req)
    session.commit()
    return RedirectResponse(
        url=_append_query(f"{web_base_url()}/connect", {"request": str(request_id)}),
        status_code=302,
        headers={"Cache-Control": "no-store"},
    )


class ConnectionInfoOut(BaseModel):
    client_name: str
    redirect_host: str


class ConnectionApproveBody(BaseModel):
    permission: Literal["read_only", "holdings_write"]


class ConnectionRedirectOut(BaseModel):
    redirect_url: str


def _redirect_host(uri: str) -> str:
    return urlsplit(uri).hostname or ""


def _pending_request(
    session: Session, request_id: UUID, *, for_update: bool = False
) -> tuple[OAuthRequest, OAuthClient]:
    stmt = select(OAuthRequest).where(OAuthRequest.id == request_id)
    if for_update:
        # Lock the client before the request, like the daily cleanup, whose
        # client delete cascades into requests. The reverse order can deadlock.
        session.scalar(
            select(OAuthClient)
            .join(OAuthRequest, OAuthRequest.client_id == OAuthClient.client_id)
            .where(OAuthRequest.id == request_id)
            .with_for_update(of=OAuthClient)
        )
        stmt = stmt.with_for_update()
    oauth_req = session.scalar(stmt)
    now = _now_utc()
    if (
        oauth_req is None
        or oauth_req.expires_at.astimezone(UTC) <= now
        or oauth_req.used_at is not None
        or oauth_req.code_hash is not None
    ):
        raise HTTPException(404, "request_not_found")
    client = session.get(OAuthClient, oauth_req.client_id)
    if client is None:
        raise HTTPException(404, "request_not_found")
    return oauth_req, client


@consent_router.get("/agent-connections/{request_id}", response_model=ConnectionInfoOut)
def get_agent_connection(
    request_id: UUID,
    session: Session = Depends(get_session),
) -> ConnectionInfoOut:
    oauth_req, client = _pending_request(session, request_id)
    return ConnectionInfoOut(
        client_name=client.client_name,
        redirect_host=_redirect_host(oauth_req.redirect_uri),
    )


@consent_router.post(
    "/agent-connections/{request_id}/approve", response_model=ConnectionRedirectOut
)
def approve_agent_connection(
    request_id: UUID,
    request: Request,
    body: ConnectionApproveBody,
    principal: Principal = Depends(current_principal),
    session: Session = Depends(get_session),
) -> ConnectionRedirectOut:
    session.scalar(select(User).where(User.id == principal.user_id).with_for_update())
    oauth_req, client = _pending_request(session, request_id, for_update=True)
    if active_token_count(session, principal.user_id, now_et()) >= 5:
        raise HTTPException(409, "token_limit")

    now = _now_utc()
    code = secrets.token_urlsafe(32)
    oauth_req.user_id = principal.user_id
    oauth_req.permission = body.permission
    oauth_req.code_hash = _hash_secret(code)
    oauth_req.code_expires_at = now + timedelta(minutes=5)
    if client.approved_at is None:
        client.approved_at = now
    user_activity.record(
        session,
        principal.user_id,
        "token",
        {"action": "connect", "permission": body.permission},
        request,
    )
    redirect_url = _append_query(
        oauth_req.redirect_uri, {"code": code, "state": oauth_req.state, "iss": api_base_url()}
    )
    session.commit()
    return ConnectionRedirectOut(redirect_url=redirect_url)


@consent_router.post("/agent-connections/{request_id}/deny", response_model=ConnectionRedirectOut)
def deny_agent_connection(
    request_id: UUID,
    session: Session = Depends(get_session),
) -> ConnectionRedirectOut:
    oauth_req, _client = _pending_request(session, request_id, for_update=True)
    oauth_req.used_at = _now_utc()
    redirect_url = _append_query(
        oauth_req.redirect_uri,
        {"error": "access_denied", "state": oauth_req.state, "iss": api_base_url()},
    )
    session.commit()
    return ConnectionRedirectOut(redirect_url=redirect_url)


def _pkce_s256(verifier: str) -> str:
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


def _parse_basic_auth(header: str | None) -> tuple[str, str] | None:
    if not header:
        return None
    scheme, _, encoded = header.partition(" ")
    if scheme.lower() != "basic" or not encoded:
        return None
    try:
        decoded = base64.b64decode(encoded.strip(), validate=True).decode("utf-8")
    except Exception:
        return None
    if ":" not in decoded:
        return None
    raw_id, raw_secret = decoded.split(":", 1)
    return unquote_plus(raw_id), unquote_plus(raw_secret)


def _form_str(form: FormData, key: str) -> str | None:
    values = form.getlist(key)
    if len(values) != 1:
        return None
    val = values[0]
    if not isinstance(val, str) or not val or "\x00" in val:
        return None
    return val


def _supplied(form: FormData, key: str) -> bool:
    """RFC 6749 section 3.2: a parameter without a value counts as omitted."""
    return any(value != "" for value in form.getlist(key))


def _has_repeated_form_fields(form: FormData, keys: tuple[str, ...]) -> bool:
    return any(len(form.getlist(key)) > 1 for key in keys)


def _authenticate_client(
    request: Request,
    form: FormData,
    session: Session,
) -> OAuthClient | JSONResponse:
    """Return the client, or the RFC 6749 error for the failed authentication."""
    header = request.headers.get("authorization", "")
    uses_basic = header.partition(" ")[0].lower() == "basic"
    if _has_repeated_form_fields(form, ("client_id", "client_secret")) or (
        uses_basic and _supplied(form, "client_secret")
    ):
        return _oauth_error(400, "invalid_request", "Use one client authentication method.")
    client = _verified_client(
        _parse_basic_auth(header) if uses_basic else None, uses_basic, form, session
    )
    if client is None:
        return _oauth_error(401, "invalid_client", "Client authentication failed.")
    return client


def _verified_client(
    basic: tuple[str, str] | None,
    uses_basic: bool,
    form: FormData,
    session: Session,
) -> OAuthClient | None:
    if uses_basic and basic is None:
        return None
    form_client_id = _form_str(form, "client_id")
    form_secret = _form_str(form, "client_secret")

    if basic is not None:
        raw_id, secret = basic
        if form_client_id is not None and form_client_id != raw_id:
            return None
        parsed_id = _parse_uuid(raw_id)
        if parsed_id is None:
            return None
        client = session.get(OAuthClient, parsed_id)
        if (
            client is None
            or client.auth_method != "client_secret_basic"
            or client.secret_hash is None
            or not hmac.compare_digest(_hash_secret(secret), client.secret_hash)
        ):
            return None
        return client

    parsed_id = _parse_uuid(form_client_id)
    if parsed_id is None:
        return None
    client = session.get(OAuthClient, parsed_id)
    if client is None:
        return None
    if client.auth_method == "none":
        if form_secret is not None:
            return None
        return client
    if client.auth_method == "client_secret_post":
        if (
            form_secret is None
            or client.secret_hash is None
            or not hmac.compare_digest(_hash_secret(form_secret), client.secret_hash)
        ):
            return None
        return client
    return None


@public_router.post("/oauth/token")
def exchange_token(
    request: Request,
    form: FormData | None = Depends(_read_form_body),
    session: Session = Depends(get_session),
) -> JSONResponse:
    if form is None:
        return _oauth_error(400, "invalid_request", "Invalid form body.")
    client = _authenticate_client(request, form, session)
    if isinstance(client, JSONResponse):
        return client

    if _has_repeated_form_fields(
        form, ("grant_type", "resource", "code", "redirect_uri", "code_verifier")
    ):
        return _oauth_error(400, "invalid_request", "Duplicate form parameter.")

    grant_type = _form_str(form, "grant_type")
    if grant_type != "authorization_code":
        return _oauth_error(400, "unsupported_grant_type", "Only authorization_code is supported.")

    if _supplied(form, "resource"):
        resource = _form_str(form, "resource")
        if resource is None or not _matches_mcp_resource(resource):
            return _oauth_error(400, "invalid_target", "Invalid resource.")

    code = _form_str(form, "code")
    redirect_uri = _form_str(form, "redirect_uri")
    code_verifier = _form_str(form, "code_verifier")
    if not code or not redirect_uri or not code_verifier:
        return _oauth_error(400, "invalid_request", "Missing required parameter.")

    if _CODE_VERIFIER_RE.fullmatch(code_verifier) is None:
        return _oauth_error(400, "invalid_grant", "Invalid code verifier.")

    computed_challenge = _pkce_s256(code_verifier)
    code_hash = _hash_secret(code)
    oauth_req = session.scalar(select(OAuthRequest).where(OAuthRequest.code_hash == code_hash))
    if (
        oauth_req is None
        or oauth_req.used_at is not None
        or oauth_req.code_expires_at is None
        or oauth_req.client_id != client.client_id
        or oauth_req.redirect_uri != redirect_uri
        or oauth_req.user_id is None
        or oauth_req.permission is None
        or not hmac.compare_digest(computed_challenge, oauth_req.code_challenge)
    ):
        return _oauth_error(400, "invalid_grant", "Invalid authorization grant.")

    # Match approve's lock order: lock user before updating the oauth request.
    session.scalar(select(User).where(User.id == oauth_req.user_id).with_for_update())
    now = _now_utc()
    consumed = cast(
        CursorResult[tuple[()]],
        session.execute(
            update(OAuthRequest)
            .where(
                OAuthRequest.id == oauth_req.id,
                OAuthRequest.used_at.is_(None),
                OAuthRequest.code_expires_at > now,
            )
            .values(used_at=now)
        ),
    )
    if consumed.rowcount != 1:
        session.rollback()
        return _oauth_error(400, "invalid_grant", "Invalid authorization grant.")

    if active_token_count(session, oauth_req.user_id, now_et()) >= 5:
        session.rollback()
        return _oauth_error(400, "invalid_grant", "Token limit reached.")

    _token_row, plaintext = new_token(
        session,
        oauth_req.user_id,
        client.client_name,
        expires_at=None,
        permission=oauth_req.permission,
    )
    session.commit()
    return JSONResponse(
        status_code=200,
        content={
            "access_token": plaintext,
            "token_type": "Bearer",
            "scope": "holdings",
        },
        headers={"Cache-Control": "no-store"},
    )


@public_router.post("/oauth/revoke")
def revoke_oauth_token(
    request: Request,
    form: FormData | None = Depends(_read_form_body),
    session: Session = Depends(get_session),
) -> JSONResponse:
    if form is None:
        return _oauth_error(400, "invalid_request", "Invalid form body.")
    client = _authenticate_client(request, form, session)
    if isinstance(client, JSONResponse):
        return client

    plaintext = _form_str(form, "token")
    if plaintext and plaintext.startswith("pfa_"):
        token = api_tokens.lookup_token(session, plaintext)
        if token is not None and token.revoked_at is None:
            token.revoked_at = now_et()
            token.revoked_by = "user"
            session.commit()
    return JSONResponse(status_code=200, content={}, headers={"Cache-Control": "no-store"})
