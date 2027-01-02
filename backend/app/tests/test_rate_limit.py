"""Signup / invite-mint rate limits (issue #190)."""

from __future__ import annotations

import logging
import uuid
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session
from starlette.requests import Request

from app.core import rate_limit
from app.core.rate_limit import (
    PORTFOLIO_OVERVIEW_COOLDOWN_SECONDS,
    RATE_LIMIT_DETAIL,
    REPORT_RESEND_COOLDOWN_SECONDS,
    RESEND_VERIFICATION_EMAIL_HOUR_LIMIT,
    RESEND_VERIFICATION_USER_HOUR_LIMIT,
    SIGNUP_IP_MINUTE_LIMIT,
    SIGNUP_IP_MINUTE_TTL,
    SIGNUP_TOKEN_FAIL_LIMIT,
    UNAVAILABLE_DETAIL,
    InMemoryBackend,
    canonical_client_id,
    check_portfolio_overview_cooldown,
    check_report_resend_cooldown,
    client_id_from_request,
    guard_known_invite_token,
    rate_limit_create_invite,
    rate_limit_enforce_resend_verification,
    rate_limit_signup,
    release_portfolio_overview_cooldown,
    release_report_resend_cooldown,
)
from app.services.invites import create_invite

_REPO_ROOT = Path(__file__).resolve().parents[3]
_CREATOR = uuid.UUID("00000000-0000-0000-0000-0000000000aa")


@pytest.fixture
def backend() -> InMemoryBackend:
    mem = InMemoryBackend()
    rate_limit.set_backend(mem)
    return mem


def _request(ip: str, *, path: str = "/") -> Request:
    return Request(
        {
            "type": "http",
            "asgi": {"version": "3.0"},
            "method": "POST",
            "path": path,
            "headers": [],
            "client": (ip, 443),
            "scheme": "http",
            "server": ("test", 80),
        }
    )


def test_canonical_ipv6_uses_slash_64() -> None:
    a = canonical_client_id("2001:db8:1:2:aaaa:bbbb:cccc:dddd")
    b = canonical_client_id("2001:db8:1:2:1111:2222:3333:4444")
    assert a == b
    assert a == "2001:db8:1:2::"


def test_canonical_ipv4_is_full_address() -> None:
    assert canonical_client_id("203.0.113.9") == "203.0.113.9"
    assert canonical_client_id("203.0.113.10") != canonical_client_id("203.0.113.9")


def test_canonical_ipv4_mapped_ipv6() -> None:
    assert canonical_client_id("::ffff:203.0.113.9") == "203.0.113.9"


def test_invite_email_lookup_uses_each_forwarded_visitor_ip(
    app_client: TestClient, backend: InMemoryBackend
) -> None:
    for visitor in range(1, 9):
        ip = f"203.0.113.{visitor}"
        response = app_client.get(
            "/auth/invite-email?token=unknown",
            headers={"X-Forwarded-For": ip, "X-Real-IP": ip},
        )
        assert response.status_code == 200
        assert response.json() == {"email": None}
    for _ in range(SIGNUP_IP_MINUTE_LIMIT - 1):
        assert (
            app_client.get(
                "/auth/invite-email?token=unknown",
                headers={"X-Forwarded-For": "203.0.113.1", "X-Real-IP": "203.0.113.1"},
            ).status_code
            == 200
        )
    assert (
        app_client.get(
            "/auth/invite-email?token=unknown",
            headers={"X-Forwarded-For": "203.0.113.1", "X-Real-IP": "203.0.113.1"},
        ).status_code
        == 429
    )


def test_incr_sets_ttl_only_on_first_hit(backend: InMemoryBackend) -> None:
    n1 = backend.incr_with_ttl("k", 60)
    ttl1 = backend.ttl("k")
    backend.advance(5)
    n2 = backend.incr_with_ttl("k", 60)
    ttl2 = backend.ttl("k")
    assert n1 == 1
    assert n2 == 2
    assert ttl1 == 60
    assert ttl2 == 55


def test_signup_sixth_request_in_one_minute_is_429(
    app_client: TestClient,
    db_session: Session,
    backend: InMemoryBackend,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    create = MagicMock(side_effect=lambda *_a, **_k: f"sub-{uuid.uuid4()}")
    monkeypatch.setattr("app.routers.auth.create_auth_user", create)
    monkeypatch.setattr("app.routers.auth.delete_auth_user", MagicMock())
    delay = MagicMock()
    monkeypatch.setattr("app.core.rate_limit.send_admin_alert_task.delay", delay)

    def _post() -> int:
        issued = create_invite(db_session, created_by=_CREATOR)
        db_session.commit()
        status: int = app_client.post(
            "/auth/signup",
            json={
                "altcha": "valid",
                "invite_token": issued.token,
                "email": f"{uuid.uuid4().hex}@example.com",
                "password": "a-long-enough-password",
                "tos_accepted": True,
            },
        ).status_code
        return status

    codes = [_post() for _ in range(SIGNUP_IP_MINUTE_LIMIT)]
    blocked = app_client.post(
        "/auth/signup",
        json={
            "altcha": "valid",
            "invite_token": "x",
            "email": "blocked@example.com",
            "password": "a-long-enough-password",
            "tos_accepted": True,
        },
    )
    assert codes == [201] * SIGNUP_IP_MINUTE_LIMIT
    assert blocked.status_code == 429
    assert blocked.json()["detail"] == RATE_LIMIT_DETAIL
    assert int(blocked.headers["retry-after"]) >= 1
    delay.assert_called()


def test_unknown_token_does_not_create_per_token_key(
    app_client: TestClient, backend: InMemoryBackend
) -> None:
    app_client.post(
        "/auth/signup",
        json={
            "altcha": "valid",
            "invite_token": "totally-unknown-token",
            "email": "n@example.com",
            "password": "a-long-enough-password",
            "tos_accepted": True,
        },
    )
    assert all("signup:token:" not in k for k in backend.stored_keys())


def test_eleventh_failure_on_known_invite_is_429(
    app_client: TestClient,
    db_session: Session,
    backend: InMemoryBackend,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("app.routers.auth.create_auth_user", MagicMock())
    issued = create_invite(db_session, created_by=_CREATOR, email="bound@example.com")
    db_session.commit()
    payload = {
        "altcha": "valid",
        "invite_token": issued.token,
        "email": "wrong@example.com",
        "password": "a-long-enough-password",
        "tos_accepted": True,
    }
    for i in range(SIGNUP_TOKEN_FAIL_LIMIT):
        resp = app_client.post("/auth/signup", json=payload)
        assert resp.status_code == 400
        # Keep this test on the token bucket, not the per-IP minute cap.
        if (i + 1) % 4 == 0:
            backend.advance(SIGNUP_IP_MINUTE_TTL + 1)
    blocked = app_client.post("/auth/signup", json=payload)
    assert blocked.status_code == 429
    assert any("signup:token:" in k for k in backend.stored_keys())


def test_create_invite_eleventh_in_one_minute_is_429(
    app_client: TestClient, backend: InMemoryBackend
) -> None:
    from app.tests.test_admin_router import _headers

    for i in range(10):
        resp = app_client.post("/admin/invites", headers=_headers(), json={})
        assert resp.status_code == 201, i
    blocked = app_client.post("/admin/invites", headers=_headers(), json={})
    assert blocked.status_code == 429
    listed = app_client.get("/admin/invites", headers=_headers())
    assert listed.status_code == 200


def test_backend_error_is_503_not_429(
    backend: InMemoryBackend, caplog: pytest.LogCaptureFixture
) -> None:
    class Boom(InMemoryBackend):
        def incr_with_ttl(self, key: str, ttl_seconds: int) -> int:
            raise rate_limit.RateLimitUnavailable

    rate_limit.set_backend(Boom())
    request = _request("203.0.113.9", path="/auth/signup")
    logging.getLogger("app.core.rate_limit").disabled = False
    with (
        caplog.at_level(logging.ERROR, logger="app.core.rate_limit"),
        pytest.raises(HTTPException) as exc,
    ):
        rate_limit_signup(request)
    assert exc.value.status_code == 503
    assert exc.value.detail == UNAVAILABLE_DETAIL
    assert any("counter store unavailable" in r.getMessage() for r in caplog.records)


def test_alert_enqueued_once_per_window(
    backend: InMemoryBackend, monkeypatch: pytest.MonkeyPatch
) -> None:
    delay = MagicMock()
    monkeypatch.setattr("app.core.rate_limit.send_admin_alert_task.delay", delay)
    request = _request("198.51.100.7", path="/auth/signup")
    for _ in range(SIGNUP_IP_MINUTE_LIMIT):
        rate_limit_signup(request)
    with pytest.raises(HTTPException) as first:
        rate_limit_signup(request)
    with pytest.raises(HTTPException) as second:
        rate_limit_signup(request)
    assert first.value.status_code == 429
    assert second.value.status_code == 429
    delay.assert_called_once()


def test_client_id_from_request_uses_peer() -> None:
    assert client_id_from_request(_request("2001:db8:1:2::abcd")) == "2001:db8:1:2::"


def test_signup_xff_keys_limiter_not_peer(app_client: TestClient, backend: InMemoryBackend) -> None:
    """A signup carrying X-Forwarded-For is keyed on that client, not the peer."""
    payload = {
        "altcha": "valid",
        "invite_token": "x",
        "email": "xff@example.com",
        "password": "a-long-enough-password",
        "tos_accepted": True,
    }
    xff = {"X-Forwarded-For": "203.0.113.50"}
    for _ in range(SIGNUP_IP_MINUTE_LIMIT):
        resp = app_client.post("/auth/signup", json=payload, headers=xff)
        assert resp.status_code != 429
    blocked = app_client.post("/auth/signup", json=payload, headers=xff)
    assert blocked.status_code == 429
    other = app_client.post(
        "/auth/signup",
        json={**payload, "email": "other@example.com"},
        headers={"X-Forwarded-For": "198.51.100.7"},
    )
    assert other.status_code != 429
    keys = backend.stored_keys()
    assert any("203.0.113.50" in k for k in keys)
    assert any("198.51.100.7" in k for k in keys)
    assert all("testclient" not in k for k in keys if "signup:ip:" in k)
    peer_only = app_client.post("/auth/signup", json={**payload, "email": "peer@example.com"})
    assert peer_only.status_code != 429


def test_signup_xff_ipv6_keys_slash_64(app_client: TestClient, backend: InMemoryBackend) -> None:
    """ProxyHeadersMiddleware rewrites the peer; limiter still keys /64."""
    payload = {
        "altcha": "valid",
        "invite_token": "x",
        "email": "xff6@example.com",
        "password": "a-long-enough-password",
        "tos_accepted": True,
    }
    xff_a = {"X-Forwarded-For": "2001:db8:1:2:aaaa:bbbb:cccc:dddd"}
    for _ in range(SIGNUP_IP_MINUTE_LIMIT):
        resp = app_client.post("/auth/signup", json=payload, headers=xff_a)
        assert resp.status_code != 429
    blocked = app_client.post("/auth/signup", json=payload, headers=xff_a)
    assert blocked.status_code == 429
    same_net = app_client.post(
        "/auth/signup",
        json={**payload, "email": "same64@example.com"},
        headers={"X-Forwarded-For": "2001:db8:1:2:1111:2222:3333:4444"},
    )
    assert same_net.status_code == 429
    other = app_client.post(
        "/auth/signup",
        json={**payload, "email": "other6@example.com"},
        headers={"X-Forwarded-For": "2001:db8:1:3:aaaa:bbbb:cccc:dddd"},
    )
    assert other.status_code != 429
    assert any("2001:db8:1:2::" in k for k in backend.stored_keys())


def test_global_invite_mint_alerts_without_blocking(
    backend: InMemoryBackend, monkeypatch: pytest.MonkeyPatch
) -> None:
    delay = MagicMock()
    monkeypatch.setattr("app.core.rate_limit.send_admin_alert_task.delay", delay)
    monkeypatch.setattr(rate_limit, "INVITE_GLOBAL_ALERT_LIMIT", 2)
    rate_limit_create_invite(_request("198.51.100.1", path="/admin/invites"))
    rate_limit_create_invite(_request("198.51.100.2", path="/admin/invites"))
    rate_limit_create_invite(_request("198.51.100.3", path="/admin/invites"))
    delay.assert_called_once()
    subject, body = delay.call_args.args
    assert "invite mint volume" in subject.lower()
    assert "Not auto-blocked" in body
    assert any("invites:global:" in k for k in backend.stored_keys())


def test_guard_skips_unknown_token(db_session: Session, backend: InMemoryBackend) -> None:
    guard_known_invite_token(db_session, "no-such")
    assert backend.stored_keys() == []


def test_dockerfile_uvicorn_trusts_caddy_proxy_headers() -> None:
    text = (_REPO_ROOT / "backend" / "Dockerfile").read_text()
    assert "--proxy-headers" in text
    assert "--forwarded-allow-ips" in text
    # Backend publishes no host port; * is the compose-network allow-list.
    assert '"*"' in text or ', "*"' in text or '--forwarded-allow-ips", "*"' in text


# --- resend email-verification limiter (issue #262, Profile Page.md §8.3) ---


def test_resend_limiter_per_user_bucket(backend: InMemoryBackend) -> None:
    for _ in range(RESEND_VERIFICATION_USER_HOUR_LIMIT):
        rate_limit_enforce_resend_verification(user_id="u1", email="a@example.com")
    with pytest.raises(HTTPException) as exc:
        rate_limit_enforce_resend_verification(user_id="u1", email="a@example.com")
    assert exc.value.status_code == 429
    # A different user is a different bucket; use a different address too so
    # the shared email bucket (asserted separately below) isn't what trips.
    rate_limit_enforce_resend_verification(user_id="u2", email="other@example.com")


def test_resend_limiter_per_email_bucket_shared_across_users(
    backend: InMemoryBackend,
) -> None:
    """The email bucket is deliberately NOT scoped by user: three different
    accounts pointing at the same address must exhaust one shared bucket,
    not three (Email Validation.md §3.4 mail-bomb reasoning)."""
    for _ in range(RESEND_VERIFICATION_EMAIL_HOUR_LIMIT):
        rate_limit_enforce_resend_verification(
            user_id=f"u{uuid.uuid4()}", email="victim@example.com"
        )
    with pytest.raises(HTTPException) as exc:
        rate_limit_enforce_resend_verification(user_id="u-other", email="victim@example.com")
    assert exc.value.status_code == 429


def test_resend_limiter_email_bucket_keyed_by_hash(backend: InMemoryBackend) -> None:
    import hashlib

    rate_limit_enforce_resend_verification(user_id="u1", email="hashed@example.com")
    stored = backend.stored_keys()
    assert any(
        "rl:resend_verification:email:" in key
        and hashlib.sha256(b"hashed@example.com").hexdigest() in key
        for key in stored
    )
    assert not any("hashed@example.com" in key for key in stored)  # never the raw address


def test_resend_limiter_fail_closed_on_redis_outage() -> None:
    class _Down:
        def incr_with_ttl(self, key: str, ttl_seconds: int) -> int:
            raise rate_limit.RateLimitUnavailable

    rate_limit.set_backend(_Down())  # type: ignore[arg-type]
    try:
        with pytest.raises(HTTPException) as exc:
            rate_limit_enforce_resend_verification(user_id="u1", email="a@example.com")
        assert exc.value.status_code == 503
    finally:
        rate_limit.set_backend(InMemoryBackend())


def test_portfolio_overview_cooldown_first_click_allowed(backend: InMemoryBackend) -> None:
    assert check_portfolio_overview_cooldown("u1") is None


def test_portfolio_overview_cooldown_second_click_reports_remaining_seconds(
    backend: InMemoryBackend,
) -> None:
    assert check_portfolio_overview_cooldown("u1") is None
    remaining = check_portfolio_overview_cooldown("u1")
    assert remaining is not None
    assert 0 < remaining <= PORTFOLIO_OVERVIEW_COOLDOWN_SECONDS


def test_portfolio_overview_cooldown_scoped_per_user(backend: InMemoryBackend) -> None:
    """One user's cooldown must not block a different user's send."""
    assert check_portfolio_overview_cooldown("u1") is None
    assert check_portfolio_overview_cooldown("u2") is None


def test_portfolio_overview_cooldown_expires(backend: InMemoryBackend) -> None:
    assert check_portfolio_overview_cooldown("u1") is None
    backend.advance(PORTFOLIO_OVERVIEW_COOLDOWN_SECONDS + 1)
    assert check_portfolio_overview_cooldown("u1") is None


def test_portfolio_overview_cooldown_does_not_alert(
    backend: InMemoryBackend, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Hitting the cooldown is routine (a user double-clicking a button),
    not abuse — unlike every other limiter in this module, it must never
    fire an ops alert."""
    alert = MagicMock()
    monkeypatch.setattr(rate_limit, "_enqueue_alert", alert)
    check_portfolio_overview_cooldown("u1")
    check_portfolio_overview_cooldown("u1")
    check_portfolio_overview_cooldown("u1")
    alert.assert_not_called()


def test_portfolio_overview_cooldown_fail_closed_on_redis_outage() -> None:
    class _Down:
        def set_nx(self, key: str, ttl_seconds: int) -> bool:
            raise rate_limit.RateLimitUnavailable

    rate_limit.set_backend(_Down())  # type: ignore[arg-type]
    try:
        with pytest.raises(HTTPException) as exc:
            check_portfolio_overview_cooldown("u1")
        assert exc.value.status_code == 503
    finally:
        rate_limit.set_backend(InMemoryBackend())


def test_portfolio_overview_cooldown_release_allows_immediate_retry(
    backend: InMemoryBackend,
) -> None:
    """Review 5100733033 leftover: a claim that's released (because the
    caller's actual enqueue failed) must not still block the next click —
    otherwise a broker blip locks the user out for the full window over a
    send that never happened."""
    assert check_portfolio_overview_cooldown("u1") is None
    release_portfolio_overview_cooldown("u1")
    assert check_portfolio_overview_cooldown("u1") is None


def test_portfolio_overview_cooldown_release_on_unclaimed_key_is_a_no_op(
    backend: InMemoryBackend,
) -> None:
    release_portfolio_overview_cooldown("never-claimed")  # must not raise


def test_portfolio_overview_cooldown_release_does_not_raise_on_redis_outage() -> None:
    class _Down:
        def delete(self, key: str) -> None:
            raise rate_limit.RateLimitUnavailable

    rate_limit.set_backend(_Down())  # type: ignore[arg-type]
    try:
        release_portfolio_overview_cooldown("u1")  # must not raise
    finally:
        rate_limit.set_backend(InMemoryBackend())


# issue #104 requirement #6: manual report-resend cooldown, keyed by
# recipient address (not user id — same set_nx claim shape as the portfolio
# overview cooldown above, but a different key dimension since the race
# it guards against, poll_report_delivery reading an overwritten Report
# row, is about the ADDRESS a send reached, not who clicked resend).


def test_report_resend_cooldown_first_send_allowed(backend: InMemoryBackend) -> None:
    assert check_report_resend_cooldown("a@example.com") is None


def test_report_resend_cooldown_second_send_reports_remaining_seconds(
    backend: InMemoryBackend,
) -> None:
    assert check_report_resend_cooldown("a@example.com") is None
    remaining = check_report_resend_cooldown("a@example.com")
    assert remaining is not None
    assert 0 < remaining <= REPORT_RESEND_COOLDOWN_SECONDS


def test_report_resend_cooldown_scoped_per_address(backend: InMemoryBackend) -> None:
    """One recipient address's cooldown must not block a different address."""
    assert check_report_resend_cooldown("a@example.com") is None
    assert check_report_resend_cooldown("b@example.com") is None


def test_report_resend_cooldown_expires(backend: InMemoryBackend) -> None:
    assert check_report_resend_cooldown("a@example.com") is None
    backend.advance(REPORT_RESEND_COOLDOWN_SECONDS + 1)
    assert check_report_resend_cooldown("a@example.com") is None


def test_report_resend_cooldown_key_never_contains_raw_address(
    backend: InMemoryBackend,
) -> None:
    check_report_resend_cooldown("someone@example.com")
    stored = backend.stored_keys()
    assert stored
    assert not any("someone@example.com" in key for key in stored)


def test_report_resend_cooldown_fail_closed_on_redis_outage() -> None:
    class _Down:
        def set_nx(self, key: str, ttl_seconds: int) -> bool:
            raise rate_limit.RateLimitUnavailable

    rate_limit.set_backend(_Down())  # type: ignore[arg-type]
    try:
        with pytest.raises(HTTPException) as exc:
            check_report_resend_cooldown("a@example.com")
        assert exc.value.status_code == 503
    finally:
        rate_limit.set_backend(InMemoryBackend())


# PR #338 review leftover (blacktomb42): release-on-failure, mirroring the
# portfolio overview cooldown's own release function — a regenerate_report
# failure after the claim must not still lock the caller out for the full
# 15 minutes over a resend that never happened.


def test_report_resend_cooldown_release_allows_immediate_retry(
    backend: InMemoryBackend,
) -> None:
    assert check_report_resend_cooldown("a@example.com") is None
    release_report_resend_cooldown("a@example.com")
    assert check_report_resend_cooldown("a@example.com") is None


def test_report_resend_cooldown_release_on_unclaimed_key_is_a_no_op(
    backend: InMemoryBackend,
) -> None:
    release_report_resend_cooldown("never-claimed@example.com")  # must not raise


def test_report_resend_cooldown_release_does_not_raise_on_redis_outage() -> None:
    class _Down:
        def delete(self, key: str) -> None:
            raise rate_limit.RateLimitUnavailable

    rate_limit.set_backend(_Down())  # type: ignore[arg-type]
    try:
        release_report_resend_cooldown("a@example.com")  # must not raise
    finally:
        rate_limit.set_backend(InMemoryBackend())


@pytest.fixture(autouse=True)
def _signup_altcha(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("app.routers.auth.verify_signup_solution", lambda _: True)
