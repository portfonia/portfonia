"""OAuth connection and MCP server acceptance contracts (#927), backed by PostgreSQL."""

from __future__ import annotations

from datetime import timedelta
from uuid import uuid4

import pytest
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import inspect, select, text
from sqlalchemy.orm import Session

from alembic import command
from app.core.config import get_settings
from app.core.database import get_engine
from app.services import api_tokens
from app.tests.conftest import TEST_USER_ID, seed_user


def _api_base() -> str:
    return get_settings().APP_BASE_URL.rstrip("/")


def _web_base() -> str:
    return get_settings().FRONTEND_URL.rstrip("/")


def test_01_metadata_documents(app_client: TestClient) -> None:
    api = _api_base()
    for path in (
        "/.well-known/oauth-protected-resource",
        "/.well-known/oauth-protected-resource/mcp",
    ):
        resp = app_client.get(path)
        assert resp.status_code == 200
        assert resp.json() == {
            "resource": f"{api}/mcp",
            "authorization_servers": [api],
            "bearer_methods_supported": ["header"],
            "scopes_supported": ["holdings"],
        }

    as_resp = app_client.get("/.well-known/oauth-authorization-server")
    assert as_resp.status_code == 200
    assert as_resp.json() == {
        "issuer": api,
        "authorization_endpoint": f"{api}/oauth/authorize",
        "token_endpoint": f"{api}/oauth/token",
        "registration_endpoint": f"{api}/oauth/register",
        "revocation_endpoint": f"{api}/oauth/revoke",
        "response_types_supported": ["code"],
        "grant_types_supported": ["authorization_code"],
        "code_challenge_methods_supported": ["S256"],
        "token_endpoint_auth_methods_supported": [
            "none",
            "client_secret_post",
            "client_secret_basic",
        ],
        "scopes_supported": ["holdings"],
        "authorization_response_iss_parameter_supported": True,
    }


def test_02_registration_rules(app_client: TestClient) -> None:
    # Public client gets no secret; Unicode C-category chars stripped and whitespace collapsed
    pub = app_client.post(
        "/oauth/register",
        json={
            "redirect_uris": ["https://client.example/callback"],
            "client_name": "Public\x00\u202e\u200b   Agent\tName",
            "token_endpoint_auth_method": "none",
            "scope": "openid profile email offline_access",
            "grant_types": ["authorization_code"],
            "extra_ignored": True,
        },
    )
    assert pub.status_code == 201
    pub_body = pub.json()
    assert pub_body["client_id"]
    assert "client_secret" not in pub_body
    assert pub_body["token_endpoint_auth_method"] == "none"
    assert pub_body["client_name"] == "Public Agent Name"

    # Default auth method is client_secret_basic and returns a secret
    priv = app_client.post(
        "/oauth/register",
        json={
            "redirect_uris": [
                "http://localhost:8080/cb",
                "http://127.0.0.1:8080/cb",
                "http://[::1]:8080/cb",
            ],
            "grant_types": ["authorization_code", "refresh_token"],
        },
    )
    assert priv.status_code == 201
    priv_body = priv.json()
    assert priv_body["token_endpoint_auth_method"] == "client_secret_basic"
    assert priv_body["client_secret"]
    assert priv_body["client_name"] == "localhost"

    # Invalid redirect URIs
    for bad_uri in (
        "https://evil.example\\.chatgpt.com/cb",
        "https://ex\u0430mple.com/cb",
        "javascript:alert(1)",
        "cursor://grok/callback",
        "http://example.com/callback",
        "https://example.com/callback#frag",
        "https://user:pass@example.com/callback",
    ):
        resp = app_client.post("/oauth/register", json={"redirect_uris": [bad_uri]})
        assert resp.status_code == 400
        assert resp.json()["error"] == "invalid_redirect_uri"

    # Empty redirect_uris / invalid auth method
    bad_meta = app_client.post("/oauth/register", json={"redirect_uris": []})
    assert bad_meta.status_code == 400
    assert bad_meta.json()["error"] == "invalid_client_metadata"

    bad_method = app_client.post(
        "/oauth/register",
        json={
            "redirect_uris": ["https://client.example/cb"],
            "token_endpoint_auth_method": "private_key_jwt",
        },
    )
    assert bad_method.status_code == 400
    assert bad_method.json()["error"] == "invalid_client_metadata"


def _register(
    client: TestClient,
    *,
    auth_method: str = "none",
    redirect_uri: str = "https://client.example/cb",
    client_name: str = "Test Agent",
) -> dict[str, object]:
    resp = client.post(
        "/oauth/register",
        json={
            "redirect_uris": [redirect_uri],
            "client_name": client_name,
            "token_endpoint_auth_method": auth_method,
        },
    )
    assert resp.status_code == 201, resp.text
    return resp.json()  # type: ignore[no-any-return]


def test_03_authorize_validation_and_long_state(
    app_client: TestClient, db_session: Session
) -> None:
    from urllib.parse import parse_qs, urlsplit
    from uuid import UUID

    from app.models.oauth import OAuthRequest

    api = _api_base()
    web = _web_base()
    reg = _register(app_client)
    client_id = str(reg["client_id"])
    cb = "https://client.example/cb"

    # Unknown client or unregistered redirect_uri -> 400 without redirect
    r_unknown = app_client.get(
        "/oauth/authorize",
        params={"client_id": str(uuid4()), "redirect_uri": cb, "response_type": "code"},
        follow_redirects=False,
    )
    assert r_unknown.status_code == 400
    assert "location" not in r_unknown.headers

    r_bad_cb = app_client.get(
        "/oauth/authorize",
        params={
            "client_id": client_id,
            "redirect_uri": "https://evil.example/cb",
            "response_type": "code",
        },
        follow_redirects=False,
    )
    assert r_bad_cb.status_code == 400
    assert "location" not in r_bad_cb.headers

    # Missing or plain code_challenge -> redirect back with error, state, iss
    for params in (
        {"client_id": client_id, "redirect_uri": cb, "response_type": "code", "state": "st1"},
        {
            "client_id": client_id,
            "redirect_uri": cb,
            "response_type": "code",
            "code_challenge": "abc",
            "code_challenge_method": "plain",
            "state": "st2",
        },
        {
            "client_id": client_id,
            "redirect_uri": cb,
            "response_type": "code",
            "code_challenge": "abc",
            "code_challenge_method": "S256",
            "resource": "https://other.example/mcp",
            "state": "st3",
        },
    ):
        resp = app_client.get("/oauth/authorize", params=params, follow_redirects=False)
        assert resp.status_code == 302
        loc = urlsplit(resp.headers["location"])
        assert f"{loc.scheme}://{loc.netloc}{loc.path}" == cb
        qs = parse_qs(loc.query)
        assert qs["error"][0] in ("invalid_request", "invalid_target")
        assert qs["state"][0] == params["state"]
        assert qs["iss"][0] == api

    # Valid authorize with 3000-char state and trailing slash on resource
    long_state = "x" * 3000
    ok = app_client.get(
        "/oauth/authorize",
        params={
            "client_id": client_id,
            "redirect_uri": cb,
            "response_type": "code",
            "code_challenge": "E9Melhoa2OwvFrEMTJguCHaoeK1t8URWbuGJSstw-cM",
            "code_challenge_method": "S256",
            "resource": f"{api}/mcp/",
            "scope": "openid profile holdings",
            "state": long_state,
        },
        follow_redirects=False,
    )
    assert ok.status_code == 302
    loc = urlsplit(ok.headers["location"])
    assert f"{loc.scheme}://{loc.netloc}{loc.path}" == f"{web}/connect"
    req_id = UUID(parse_qs(loc.query)["request"][0])
    stored = db_session.get(OAuthRequest, req_id)
    assert stored is not None
    assert stored.state == long_state
    assert (stored.expires_at - stored.created_at).total_seconds() == 3600

    # 3000-char state returned unchanged in final redirect after approval
    seed_user(db_session, TEST_USER_ID)
    db_session.commit()
    approve_resp = app_client.post(
        f"/me/agent-connections/{req_id}/approve", json={"permission": "read_only"}
    )
    assert approve_resp.status_code == 200
    final_qs = parse_qs(urlsplit(approve_resp.json()["redirect_url"]).query)
    assert final_qs["state"] == [long_state]

    # Malformed code_challenge redirects back with invalid_request
    bad_ch = app_client.get(
        "/oauth/authorize",
        params={
            "client_id": client_id,
            "redirect_uri": cb,
            "response_type": "code",
            "code_challenge": "too-short",
            "code_challenge_method": "S256",
            "state": "ch-st",
        },
        follow_redirects=False,
    )
    assert bad_ch.status_code == 302
    assert parse_qs(urlsplit(bad_ch.headers["location"]).query)["error"] == ["invalid_request"]

    # RFC 8252 section 7.3: loopback http port may differ; host/path/scheme/https port must match
    loop_reg = _register(app_client, redirect_uri="http://127.0.0.1:12345/callback")
    loop_cid = str(loop_reg["client_id"])
    loop_ok = app_client.get(
        "/oauth/authorize",
        params={
            "client_id": loop_cid,
            "redirect_uri": "http://127.0.0.1:54321/callback",
            "response_type": "code",
            "code_challenge": "E9Melhoa2OwvFrEMTJguCHaoeK1t8URWbuGJSstw-cM",
            "code_challenge_method": "S256",
        },
        follow_redirects=False,
    )
    assert loop_ok.status_code == 302
    loop_loc = urlsplit(loop_ok.headers["location"])
    assert f"{loop_loc.scheme}://{loop_loc.netloc}{loop_loc.path}" == f"{web}/connect"
    for bad_cb in (
        "http://localhost:54321/callback",
        "http://127.0.0.1:54321/other",
        "https://127.0.0.1:12345/callback",
    ):
        bad_loop = app_client.get(
            "/oauth/authorize",
            params={
                "client_id": loop_cid,
                "redirect_uri": bad_cb,
                "response_type": "code",
                "code_challenge": "E9Melhoa2OwvFrEMTJguCHaoeK1t8URWbuGJSstw-cM",
                "code_challenge_method": "S256",
            },
            follow_redirects=False,
        )
        assert bad_loop.status_code == 400
        assert "location" not in bad_loop.headers

    bad_https_port = app_client.get(
        "/oauth/authorize",
        params={
            "client_id": client_id,
            "redirect_uri": "https://client.example:8443/cb",
            "response_type": "code",
            "code_challenge": "E9Melhoa2OwvFrEMTJguCHaoeK1t8URWbuGJSstw-cM",
            "code_challenge_method": "S256",
        },
        follow_redirects=False,
    )
    assert bad_https_port.status_code == 400
    assert "location" not in bad_https_port.headers


def _pkce_pair(verifier: str = "dBjftJeZ4CVP-mB92K27uhbUJU1p1r_wW1gFWFOEjXk") -> tuple[str, str]:
    import base64
    import hashlib

    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
    return verifier, challenge


def _start_authorize(
    client: TestClient,
    client_id: str,
    redirect_uri: str,
    challenge: str,
    state: str = "state-1",
) -> str:
    from urllib.parse import parse_qs, urlsplit

    resp = client.get(
        "/oauth/authorize",
        params={
            "client_id": client_id,
            "redirect_uri": redirect_uri,
            "response_type": "code",
            "code_challenge": challenge,
            "code_challenge_method": "S256",
            "state": state,
        },
        follow_redirects=False,
    )
    assert resp.status_code == 302, resp.text
    return parse_qs(urlsplit(resp.headers["location"]).query)["request"][0]


def test_06_deny_and_double_approve(app_client: TestClient, db_session: Session) -> None:
    from urllib.parse import parse_qs, urlsplit

    from app.models.user_activity import UserActivity

    seed_user(db_session, TEST_USER_ID)
    db_session.commit()
    cb = "https://client.example/cb"
    reg = _register(app_client, redirect_uri=cb, client_name="My Agent")
    _, challenge = _pkce_pair()

    # Deny path
    req_id = _start_authorize(app_client, str(reg["client_id"]), cb, challenge, state="deny-st")
    info = app_client.get(f"/me/agent-connections/{req_id}")
    assert info.status_code == 200
    assert info.json() == {"client_name": "My Agent", "redirect_host": "client.example"}

    deny = app_client.post(f"/me/agent-connections/{req_id}/deny")
    assert deny.status_code == 200
    qs = parse_qs(urlsplit(deny.json()["redirect_url"]).query)
    assert qs["error"] == ["access_denied"]
    assert qs["state"] == ["deny-st"]
    assert qs["iss"] == [_api_base()]

    assert app_client.get(f"/me/agent-connections/{req_id}").status_code == 404
    assert (
        app_client.post(
            f"/me/agent-connections/{req_id}/approve", json={"permission": "read_only"}
        ).status_code
        == 404
    )

    # Approve twice fails on second attempt
    req_id2 = _start_authorize(app_client, str(reg["client_id"]), cb, challenge, state="app-st")
    ok = app_client.post(
        f"/me/agent-connections/{req_id2}/approve", json={"permission": "holdings_write"}
    )
    assert ok.status_code == 200
    qs2 = parse_qs(urlsplit(ok.json()["redirect_url"]).query)
    assert "code" in qs2 and qs2["state"] == ["app-st"] and qs2["iss"] == [_api_base()]

    assert (
        app_client.post(
            f"/me/agent-connections/{req_id2}/approve", json={"permission": "holdings_write"}
        ).status_code
        == 404
    )
    activity = db_session.scalar(
        select(UserActivity).where(
            UserActivity.user_id == TEST_USER_ID, UserActivity.event == "token"
        )
    )
    assert activity is not None
    assert activity.detail.get("action") == "connect"


def test_07_five_active_tokens_limit_on_approve(
    app_client: TestClient, db_session: Session
) -> None:
    seed_user(db_session, TEST_USER_ID)
    for i in range(5):
        api_tokens.new_token(db_session, TEST_USER_ID, f"t{i}", None, permission="read_only")
    db_session.commit()

    cb = "https://client.example/cb"
    reg = _register(app_client, redirect_uri=cb)
    _, challenge = _pkce_pair()
    req_id = _start_authorize(app_client, str(reg["client_id"]), cb, challenge)

    resp = app_client.post(
        f"/me/agent-connections/{req_id}/approve", json={"permission": "read_only"}
    )
    assert resp.status_code == 409
    assert resp.json()["detail"] == "token_limit"


def _approve(client: TestClient, req_id: str, permission: str = "holdings_write") -> str:
    from urllib.parse import parse_qs, urlsplit

    resp = client.post(f"/me/agent-connections/{req_id}/approve", json={"permission": permission})
    assert resp.status_code == 200, resp.text
    return str(parse_qs(urlsplit(resp.json()["redirect_url"]).query)["code"][0])


def test_05_token_exchange_invalid_grants(app_client: TestClient, db_session: Session) -> None:
    from app.models.api_token import ApiToken
    from app.models.oauth import OAuthRequest

    seed_user(db_session, TEST_USER_ID)
    db_session.commit()
    cb = "https://client.example/cb"
    reg = _register(app_client, redirect_uri=cb, auth_method="none")
    other = _register(app_client, redirect_uri=cb, auth_method="none")
    verifier, challenge = _pkce_pair()

    def _issue() -> tuple[str, str]:
        rid = _start_authorize(app_client, str(reg["client_id"]), cb, challenge)
        return rid, _approve(app_client, rid)

    # Wrong verifier (well-formed 43-char PKCE verifier)
    _, code1 = _issue()
    r = app_client.post(
        "/oauth/token",
        data={
            "grant_type": "authorization_code",
            "client_id": str(reg["client_id"]),
            "code": code1,
            "redirect_uri": cb,
            "code_verifier": "a" * 43,
        },
    )
    assert r.status_code == 400 and r.json()["error"] == "invalid_grant"

    # Different client
    r = app_client.post(
        "/oauth/token",
        data={
            "grant_type": "authorization_code",
            "client_id": str(other["client_id"]),
            "code": code1,
            "redirect_uri": cb,
            "code_verifier": verifier,
        },
    )
    assert r.status_code == 400 and r.json()["error"] == "invalid_grant"

    # An invalid resource, or two client authentication methods, leaves the code unused.
    exchange = {
        "grant_type": "authorization_code",
        "client_id": str(reg["client_id"]),
        "code": code1,
        "redirect_uri": cb,
        "code_verifier": verifier,
    }
    for bad_resource in ("https://other.example/mcp", f"{_api_base()}/mcp//", "\x00"):
        r = app_client.post("/oauth/token", data={**exchange, "resource": bad_resource})
        assert r.status_code == 400 and r.json()["error"] == "invalid_target"
    r = app_client.post("/oauth/token", data={**exchange, "client_secret": "x"}, auth=("a", "b"))
    assert r.status_code == 400 and r.json()["error"] == "invalid_request"

    # Different redirect_uri
    r = app_client.post(
        "/oauth/token",
        data={
            "grant_type": "authorization_code",
            "client_id": str(reg["client_id"]),
            "code": code1,
            "redirect_uri": "https://other.example/cb",
            "code_verifier": verifier,
        },
    )
    assert r.status_code == 400 and r.json()["error"] == "invalid_grant"

    # Expired code
    from uuid import UUID

    rid2, code2 = _issue()
    req2 = db_session.get(OAuthRequest, UUID(rid2))
    assert req2 is not None
    req2.code_expires_at = api_tokens.now_et() - timedelta(seconds=1)
    db_session.commit()
    r = app_client.post(
        "/oauth/token",
        data={
            "grant_type": "authorization_code",
            "client_id": str(reg["client_id"]),
            "code": code2,
            "redirect_uri": cb,
            "code_verifier": verifier,
        },
    )
    assert r.status_code == 400 and r.json()["error"] == "invalid_grant"

    assert db_session.scalars(select(ApiToken)).all() == []

    # Valid exchange succeeds once; second use fails with invalid_grant
    ok = app_client.post(
        "/oauth/token",
        data={
            "grant_type": "authorization_code",
            "client_id": str(reg["client_id"]),
            "code": code1,
            "redirect_uri": cb,
            "code_verifier": verifier,
        },
    )
    assert ok.status_code == 200
    assert "expires_in" not in ok.json()
    assert ok.headers.get("cache-control") == "no-store"

    replay = app_client.post(
        "/oauth/token",
        data={
            "grant_type": "authorization_code",
            "client_id": str(reg["client_id"]),
            "code": code1,
            "redirect_uri": cb,
            "code_verifier": verifier,
        },
    )
    assert replay.status_code == 400 and replay.json()["error"] == "invalid_grant"
    assert len(db_session.scalars(select(ApiToken)).all()) == 1


def test_05_code_expiry_across_autumn_dst(
    app_client: TestClient, db_session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    from datetime import UTC, datetime

    from app.models.api_token import ApiToken
    from app.routers import oauth as oauth_mod

    seed_user(db_session, TEST_USER_ID)
    db_session.commit()
    cb = "https://client.example/cb"
    reg = _register(app_client, redirect_uri=cb, auth_method="none")
    verifier, challenge = _pkce_pair()

    # 2026-11-01 01:58 EDT is 05:58 UTC; 6 elapsed minutes later is 06:04 UTC (01:04 EST)
    clock = datetime(2026, 11, 1, 5, 58, tzinfo=UTC)
    monkeypatch.setattr(oauth_mod, "_now_utc", lambda: clock)
    rid = _start_authorize(app_client, str(reg["client_id"]), cb, challenge)
    code = _approve(app_client, rid)

    clock = datetime(2026, 11, 1, 6, 4, tzinfo=UTC)
    resp = app_client.post(
        "/oauth/token",
        data={
            "grant_type": "authorization_code",
            "client_id": str(reg["client_id"]),
            "code": code,
            "redirect_uri": cb,
            "code_verifier": verifier,
        },
    )
    assert resp.status_code == 400
    assert resp.json()["error"] == "invalid_grant"
    assert db_session.scalars(select(ApiToken)).all() == []


def _mcp_call(
    client: TestClient,
    token: str,
    method: str,
    params: dict[str, object] | None = None,
    req_id: int = 1,
    user_agent: bytes = b"test-agent",
) -> dict[str, object]:
    payload: dict[str, object] = {"jsonrpc": "2.0", "id": req_id, "method": method}
    if params is not None:
        payload["params"] = params
    resp = client.post(
        "/mcp",
        headers=[
            (b"Authorization", f"Bearer {token}".encode()),
            (b"Accept", b"application/json, text/event-stream"),
            (b"Host", b"localhost"),
            (b"User-Agent", user_agent),
        ],
        json=payload,
    )
    assert resp.status_code == 200, f"{resp.status_code}: {resp.text}"
    return resp.json()  # type: ignore[no-any-return]


@pytest.mark.parametrize("auth_method", ["none", "client_secret_post", "client_secret_basic"])
def test_04_full_flow_each_auth_method(
    db_session: Session, monkeypatch: pytest.MonkeyPatch, auth_method: str
) -> None:
    import base64

    from app.core.database import get_session
    from app.core.deps import Principal, current_principal
    from app.main import app
    from app.models.api_token import ApiToken

    monkeypatch.setattr("app.core.agent_limits.quiet_retry_after", lambda _: None)
    monkeypatch.setattr(
        "app.tasks.notification_tasks.send_api_access_notice_task.delay", lambda _: None
    )
    seed_user(db_session, TEST_USER_ID)
    db_session.commit()

    app.dependency_overrides[get_session] = lambda: (yield db_session)
    app.dependency_overrides[current_principal] = lambda: Principal(user_id=TEST_USER_ID)
    try:
        with TestClient(app, base_url="http://localhost") as client:
            cb = "https://client.example/cb"
            reg = _register(
                client, redirect_uri=cb, auth_method=auth_method, client_name=f"Agent {auth_method}"
            )
            client_id = str(reg["client_id"])
            verifier, challenge = _pkce_pair()
            req_id = _start_authorize(client, client_id, cb, challenge)
            code = _approve(client, req_id, permission="read_only")

            data = {
                "grant_type": "authorization_code",
                "code": code,
                "redirect_uri": cb,
                "code_verifier": verifier,
            }
            headers: dict[str, str] = {}
            if auth_method == "none":
                data["client_id"] = client_id
            elif auth_method == "client_secret_post":
                data["client_id"] = client_id
                data["client_secret"] = str(reg["client_secret"])
            else:
                # RFC 6749: client_id may come from Basic header alone
                creds = base64.b64encode(f"{client_id}:{reg['client_secret']}".encode()).decode()
                headers["Authorization"] = f"Basic {creds}"

            tok_resp = client.post("/oauth/token", data=data, headers=headers)
            assert tok_resp.status_code == 200, tok_resp.text
            access_token = tok_resp.json()["access_token"]
            assert access_token.startswith("pfa_")

            row = db_session.scalar(
                select(ApiToken).where(ApiToken.token_hash == api_tokens.token_hash(access_token))
            )
            assert row is not None
            assert row.name == f"Agent {auth_method}"
            assert row.permission == "read_only"

            tools_resp = _mcp_call(client, access_token, "tools/list")
            tool_names = {t["name"] for t in tools_resp["result"]["tools"]}  # type: ignore[index]
            assert tool_names == {
                "get_holdings",
                "add_holding",
                "update_holding",
                "remove_holding",
                "get_news",
                "list_reports",
                "get_calendar",
                "get_technical_position",
                "run_risk_tool",
                "get_account",
            }

            holdings_resp = _mcp_call(
                client, access_token, "tools/call", {"name": "get_holdings", "arguments": {}}
            )
            assert holdings_resp["result"].get("isError") is not True  # type: ignore[attr-defined]
    finally:
        app.dependency_overrides.clear()


def test_08_mcp_auth_challenge(db_session: Session, monkeypatch: pytest.MonkeyPatch) -> None:
    import time

    from app.core.database import get_session
    from app.main import app
    from app.services.auth_provider import AccessTokenClaims

    seed_user(db_session, TEST_USER_ID)
    revoked_row, revoked_tok = api_tokens.new_token(db_session, TEST_USER_ID, "rev", None)
    revoked_row.revoked_at = api_tokens.now_et()
    revoked_row.revoked_by = "user"
    db_session.commit()

    def _valid_session_jwt(_token: str) -> AccessTokenClaims:
        return AccessTokenClaims(
            authenticated_at=time.time(),
            sub=f"sub-{TEST_USER_ID}",
            email=f"{TEST_USER_ID}@example.com",
            session_id="sess-927",
        )

    monkeypatch.setattr("app.core.deps.verify_access_token", _valid_session_jwt)

    expected_www_auth = (
        f'Bearer resource_metadata="{_api_base()}/.well-known/oauth-protected-resource/mcp"'
    )
    app.dependency_overrides[get_session] = lambda: (yield db_session)
    try:
        with TestClient(app, base_url="http://localhost") as client:
            session_hdr = {"Authorization": "Bearer valid.session.jwt"}
            assert client.get("/me/api-tokens", headers=session_hdr).status_code == 200
            for hdrs in (
                {"Host": "localhost"},
                {"Host": "localhost", "Authorization": f"Bearer {revoked_tok}"},
                {"Host": "localhost", **session_hdr},
            ):
                resp = client.post(
                    "/mcp",
                    headers={**hdrs, "Accept": "application/json, text/event-stream"},
                    json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
                )
                assert resp.status_code == 401
                assert resp.headers.get("www-authenticate") == expected_www_auth
    finally:
        app.dependency_overrides.clear()


def test_09_mcp_holdings_writes_audit_and_readonly(
    db_session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    import json
    from uuid import UUID

    from app.core.database import get_session
    from app.main import app
    from app.models.api_audit_log import ApiAuditLog
    from app.models.holding import Holding

    monkeypatch.setattr("app.core.agent_limits.quiet_retry_after", lambda _: None)
    monkeypatch.setattr("app.tasks.capture_tasks.backfill_ohlcv_task.delay", lambda _: None)
    monkeypatch.setattr("app.tasks.capture_tasks.backfill_fund_navs_task.delay", lambda _: None)
    monkeypatch.setattr(
        "app.tasks.notification_tasks.send_api_access_notice_task.delay", lambda _: None
    )
    monkeypatch.setattr(
        "app.tasks.notification_tasks.send_api_modification_notice_task.delay", lambda _: None
    )
    seed_user(db_session, TEST_USER_ID)
    _, write_tok = api_tokens.new_token(
        db_session, TEST_USER_ID, "writer", None, permission="holdings_write"
    )
    _, read_tok = api_tokens.new_token(
        db_session, TEST_USER_ID, "reader", None, permission="read_only"
    )
    db_session.commit()

    def _audit_ids() -> set[int]:
        return {
            a.id
            for a in db_session.scalars(
                select(ApiAuditLog).where(ApiAuditLog.user_id == TEST_USER_ID)
            ).all()
        }

    def _new_audit(before: set[int]) -> ApiAuditLog:
        rows = [
            a
            for a in db_session.scalars(
                select(ApiAuditLog).where(ApiAuditLog.user_id == TEST_USER_ID)
            ).all()
            if a.id not in before
        ]
        assert len(rows) == 1
        return rows[0]

    app.dependency_overrides[get_session] = lambda: (yield db_session)
    try:
        with TestClient(app, base_url="http://localhost") as client:
            # Read-only cannot write
            ro = _mcp_call(
                client,
                read_tok,
                "tools/call",
                {
                    "name": "add_holding",
                    "arguments": {
                        "version": "0",
                        "holding": {"name": "A", "currency": "USD", "pricing_mode": "manual"},
                    },
                },
            )
            assert ro["result"]["isError"] is True  # type: ignore[index]
            assert "holdings_write_required" in str(ro["result"]["content"])  # type: ignore[index]

            # Add first holding
            before = _audit_ids()
            add1 = _mcp_call(
                client,
                write_tok,
                "tools/call",
                {
                    "name": "add_holding",
                    "arguments": {
                        "version": "0",
                        "holding": {"name": "Alpha", "currency": "USD", "pricing_mode": "manual"},
                    },
                },
                user_agent=b"Agent \xe9",
            )
            assert add1["result"].get("isError") is not True  # type: ignore[attr-defined]
            d1 = json.loads(add1["result"]["content"][0]["text"])  # type: ignore[index]
            h1_id = d1["holding"]["id"]
            db_session.expire_all()
            h1 = db_session.get(Holding, UUID(h1_id))
            assert h1 is not None and h1.user_id == TEST_USER_ID and h1.name == "Alpha"
            a_add1 = _new_audit(before)
            assert a_add1.status_code == 201 and a_add1.endpoint == "/agent/v1/holdings"
            # TestClient sends the header as UTF-8; the audit row holds those bytes unchanged.
            assert a_add1.user_agent == b"Agent \xc3\xa9".decode("latin-1")

            # Add second holding so we can remove the first (cannot remove last)
            add2 = _mcp_call(
                client,
                write_tok,
                "tools/call",
                {
                    "name": "add_holding",
                    "arguments": {
                        "version": d1["version"],
                        "holding": {"name": "Beta", "currency": "USD", "pricing_mode": "manual"},
                    },
                },
            )
            d2 = json.loads(add2["result"]["content"][0]["text"])  # type: ignore[index]

            # Update first holding
            before = _audit_ids()
            upd = _mcp_call(
                client,
                write_tok,
                "tools/call",
                {
                    "name": "update_holding",
                    "arguments": {
                        "holding_id": h1_id,
                        "version": d2["version"],
                        "changes": {"notes": "updated via mcp"},
                    },
                },
            )
            assert upd["result"].get("isError") is not True  # type: ignore[attr-defined]
            d3 = json.loads(upd["result"]["content"][0]["text"])  # type: ignore[index]
            db_session.expire_all()
            h1 = db_session.get(Holding, UUID(h1_id))
            assert h1 is not None and h1.notes == "updated via mcp"
            a_upd = _new_audit(before)
            assert a_upd.status_code == 200 and a_upd.endpoint == "/agent/v1/holdings/{holding_id}"

            # Remove first holding
            before = _audit_ids()
            rem = _mcp_call(
                client,
                write_tok,
                "tools/call",
                {
                    "name": "remove_holding",
                    "arguments": {"holding_id": h1_id, "version": d3["version"]},
                },
            )
            assert rem["result"].get("isError") is not True  # type: ignore[attr-defined]
            db_session.expire_all()
            assert db_session.get(Holding, UUID(h1_id)) is None
            a_rem = _new_audit(before)
            assert a_rem.status_code == 200 and a_rem.endpoint == "/agent/v1/holdings/{holding_id}"
    finally:
        app.dependency_overrides.clear()


def test_10_mcp_jade_pricing_error(db_session: Session, monkeypatch: pytest.MonkeyPatch) -> None:
    from app.core.database import get_session
    from app.main import app
    from app.mcp_server import _PRICING_SENTENCE

    monkeypatch.setattr("app.core.agent_limits.quiet_retry_after", lambda _: None)
    seed_user(db_session, TEST_USER_ID)
    _, tok = api_tokens.new_token(db_session, TEST_USER_ID, "free", None, permission="read_only")
    db_session.commit()

    app.dependency_overrides[get_session] = lambda: (yield db_session)
    try:
        with TestClient(app, base_url="http://localhost") as client:
            res = _mcp_call(
                client,
                tok,
                "tools/call",
                {"name": "run_risk_tool", "arguments": {"tool": "replay"}},
            )
            assert res["result"]["isError"] is True  # type: ignore[index]
            text_out = str(res["result"]["content"])  # type: ignore[index]
            assert _PRICING_SENTENCE in text_out
    finally:
        app.dependency_overrides.clear()


def test_11_oauth_revoke_stops_mcp(db_session: Session, monkeypatch: pytest.MonkeyPatch) -> None:
    from app.core.database import get_session
    from app.core.deps import Principal, current_principal
    from app.main import app

    monkeypatch.setattr("app.core.agent_limits.quiet_retry_after", lambda _: None)
    seed_user(db_session, TEST_USER_ID)
    db_session.commit()

    app.dependency_overrides[get_session] = lambda: (yield db_session)
    app.dependency_overrides[current_principal] = lambda: Principal(user_id=TEST_USER_ID)
    try:
        with TestClient(app, base_url="http://localhost") as client:
            cb = "https://client.example/cb"
            reg = _register(client, redirect_uri=cb, auth_method="client_secret_post")
            cid = str(reg["client_id"])
            csec = str(reg["client_secret"])
            verifier, challenge = _pkce_pair()
            rid = _start_authorize(client, cid, cb, challenge)
            code = _approve(client, rid, permission="read_only")
            tok = client.post(
                "/oauth/token",
                data={
                    "grant_type": "authorization_code",
                    "client_id": cid,
                    "client_secret": csec,
                    "code": code,
                    "redirect_uri": cb,
                    "code_verifier": verifier,
                },
            ).json()["access_token"]

            ok = _mcp_call(client, tok, "tools/call", {"name": "get_account", "arguments": {}})
            assert ok["result"].get("isError") is not True  # type: ignore[attr-defined]

            rev = client.post(
                "/oauth/revoke",
                data={"client_id": cid, "client_secret": csec, "token": tok},
            )
            assert rev.status_code == 200

            after = client.post(
                "/mcp",
                headers={
                    "Authorization": f"Bearer {tok}",
                    "Accept": "application/json, text/event-stream",
                    "Host": "localhost",
                },
                json={"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
            )
            assert after.status_code == 401
    finally:
        app.dependency_overrides.clear()


def test_12_migration_upgrade_downgrade(alembic_cfg: Config) -> None:
    command.upgrade(alembic_cfg, "k89900000001")
    engine = get_engine()
    assert "oauth_clients" not in inspect(engine).get_table_names()
    assert "oauth_requests" not in inspect(engine).get_table_names()

    command.upgrade(alembic_cfg, "head")
    tables = inspect(engine).get_table_names()
    assert "oauth_clients" in tables
    assert "oauth_requests" in tables

    command.downgrade(alembic_cfg, "k89900000001")
    tables = inspect(engine).get_table_names()
    assert "oauth_clients" not in tables
    assert "oauth_requests" not in tables

    command.upgrade(alembic_cfg, "head")


def test_12_cleanup_deletes_only_old_rows(
    db_session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.models.oauth import OAuthClient, OAuthRequest
    from app.tasks.operational_events_tasks import cleanup_operational_events

    seed_user(db_session, TEST_USER_ID)
    now = api_tokens.now_et()

    old_unapproved = OAuthClient(
        client_id=uuid4(),
        client_name="Old Unapproved",
        redirect_uris=["https://example.com/cb"],
        auth_method="none",
        secret_hash=None,
        created_at=now - timedelta(days=8),
        approved_at=None,
    )
    fresh_unapproved = OAuthClient(
        client_id=uuid4(),
        client_name="Fresh Unapproved",
        redirect_uris=["https://example.com/cb"],
        auth_method="none",
        secret_hash=None,
        created_at=now - timedelta(days=6),
        approved_at=None,
    )
    old_approved = OAuthClient(
        client_id=uuid4(),
        client_name="Old Approved",
        redirect_uris=["https://example.com/cb"],
        auth_method="none",
        secret_hash=None,
        created_at=now - timedelta(days=30),
        approved_at=now - timedelta(days=29),
    )
    old_req = OAuthRequest(
        id=uuid4(),
        client_id=old_approved.client_id,
        redirect_uri="https://example.com/cb",
        state="s",
        code_challenge="challenge",
        created_at=now - timedelta(days=2),
        expires_at=now - timedelta(days=2) + timedelta(minutes=60),
    )
    fresh_req = OAuthRequest(
        id=uuid4(),
        client_id=old_approved.client_id,
        redirect_uri="https://example.com/cb",
        state="s2",
        code_challenge="challenge2",
        created_at=now - timedelta(hours=12),
        expires_at=now - timedelta(hours=11),
    )
    old_unapproved_id = old_unapproved.client_id
    fresh_unapproved_id = fresh_unapproved.client_id
    old_approved_id = old_approved.client_id
    old_req_id = old_req.id
    fresh_req_id = fresh_req.id

    db_session.add_all([old_unapproved, fresh_unapproved, old_approved, old_req, fresh_req])
    db_session.commit()

    result = cleanup_operational_events.run()
    assert result["oauth_requests_deleted"] == 1
    assert result["oauth_clients_deleted"] == 1

    remaining_clients = set(db_session.scalars(select(OAuthClient.client_id)).all())
    assert old_unapproved_id not in remaining_clients
    assert fresh_unapproved_id in remaining_clients
    assert old_approved_id in remaining_clients

    remaining_reqs = set(db_session.scalars(select(OAuthRequest.id)).all())
    assert old_req_id not in remaining_reqs
    assert fresh_req_id in remaining_reqs

    # Verify raw table existence with text query
    assert (
        db_session.execute(
            text("SELECT count(*) FROM oauth_clients WHERE client_id = :id"),
            {"id": old_approved_id},
        ).scalar_one()
        == 1
    )
