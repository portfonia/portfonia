"""Issue #960 acceptance contracts, backed by PostgreSQL; no real Auth calls."""

from __future__ import annotations

import time
from collections.abc import Iterator
from datetime import datetime, timedelta
from unittest.mock import MagicMock
from uuid import UUID

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.database import get_session
from app.core.deps import current_principal
from app.core.rate_limit import RateLimitUnavailable
from app.core.timezones import ET
from app.main import app
from app.models.api_token import ApiToken
from app.models.user import User
from app.models.user_activity import UserActivity
from app.services.api_tokens import new_token
from app.services.auth_provider import AccessTokenClaims, AuthProviderError
from app.tests.conftest import TEST_USER_ID, U1_USER_ID, U2_USER_ID, seed_user

UA_CHROME_WIN = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0.0.0 Safari/537.36"
)
UA_EDGE_MAC = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0.0.0 Safari/537.36 Edg/130.0.0.0"
)
UA_SAFARI_IOS = (
    "Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X) "
    "AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.0 Mobile/15E148 Safari/604.1"
)


@pytest.fixture
def raw_client(db_session: Session) -> Iterator[TestClient]:
    def _override_session() -> Iterator[Session]:
        yield db_session

    app.dependency_overrides[get_session] = _override_session
    app.dependency_overrides.pop(current_principal, None)
    try:
        yield TestClient(app)
    finally:
        app.dependency_overrides.clear()


def _claims(
    user: User,
    *,
    session_id: str,
    authenticated_at: float,
) -> AccessTokenClaims:
    assert user.auth_subject is not None
    return AccessTokenClaims(
        sub=user.auth_subject,
        email=user.email,
        session_id=session_id,
        authenticated_at=authenticated_at,
    )


def _auth_headers(ua: str | None = UA_CHROME_WIN) -> dict[str, str]:
    headers = {"Authorization": "Bearer valid.token"}
    if ua is not None:
        headers["User-Agent"] = ua
    return headers


def test_remembered_session_survives_idle_and_lifetime_until_30_days(
    raw_client: TestClient,
    db_session: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.models.user_session import UserSession

    user = seed_user(db_session, TEST_USER_ID, "remembered@example.com")
    now_ts = time.time()
    claims = _claims(user, session_id="sess-remembered", authenticated_at=now_ts)
    monkeypatch.setattr("app.core.deps.verify_access_token", lambda _: claims)

    # First request creates session row; remember it within 10 minutes.
    assert (
        raw_client.post("/me/sessions/current/remember", headers=_auth_headers()).status_code == 204
    )
    status_resp = raw_client.get("/auth/session-status", headers=_auth_headers())
    assert status_resp.status_code == 200
    assert status_resp.json()["remembered"] is True

    # 16 minutes idle and 9 hours after sign-in -> still accepted.
    row = db_session.scalar(select(UserSession).where(UserSession.session_id == "sess-remembered"))
    assert row is not None
    row.last_seen_at = datetime.now(tz=ET) - timedelta(minutes=16)
    db_session.commit()
    claims = _claims(user, session_id="sess-remembered", authenticated_at=now_ts - 9 * 3600)
    monkeypatch.setattr("app.core.deps.verify_access_token", lambda _: claims)
    monkeypatch.setattr("app.core.deps.is_idle", lambda *a, **k: True)
    assert raw_client.get("/auth/session-status", headers=_auth_headers()).status_code == 200

    # 29 days since last use -> still accepted.
    row = db_session.scalar(select(UserSession).where(UserSession.session_id == "sess-remembered"))
    assert row is not None
    row.last_seen_at = datetime.now(tz=ET) - timedelta(days=29)
    db_session.commit()
    assert raw_client.get("/auth/session-status", headers=_auth_headers()).status_code == 200

    # 31 days since last use -> rejected 401.
    row = db_session.scalar(select(UserSession).where(UserSession.session_id == "sess-remembered"))
    assert row is not None
    row.last_seen_at = datetime.now(tz=ET) - timedelta(days=31)
    db_session.commit()
    assert raw_client.get("/auth/session-status", headers=_auth_headers()).status_code == 401


def test_normal_session_rejected_at_16m_idle_and_9h_lifetime(
    raw_client: TestClient,
    db_session: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.core import idle_activity

    user = seed_user(db_session, TEST_USER_ID, "normal@example.com")
    now_ts = time.time()
    claims = _claims(user, session_id="sess-normal", authenticated_at=now_ts)
    monkeypatch.setattr("app.core.deps.verify_access_token", lambda _: claims)

    resp = raw_client.get("/auth/session-status", headers=_auth_headers())
    assert resp.status_code == 200
    assert resp.json()["remembered"] is False

    # 16 minutes idle via real is_idle and stored activity timestamp -> 401.
    idle_activity.touch_activity(user.id, session_id="sess-normal", now=now_ts - 16 * 60)
    assert raw_client.get("/auth/session-status", headers=_auth_headers()).status_code == 401

    # Not idle, but 9 hours after sign-in -> 401.
    idle_activity.touch_activity(user.id, session_id="sess-normal", now=now_ts)
    claims = _claims(user, session_id="sess-normal", authenticated_at=now_ts - 9 * 3600)
    monkeypatch.setattr("app.core.deps.verify_access_token", lambda _: claims)
    assert raw_client.get("/auth/session-status", headers=_auth_headers()).status_code == 401


def test_remember_returns_403_at_11_minutes_after_sign_in(
    raw_client: TestClient,
    db_session: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    user = seed_user(db_session, TEST_USER_ID, "late@example.com")
    claims = _claims(user, session_id="sess-late", authenticated_at=time.time() - 11 * 60)
    monkeypatch.setattr("app.core.deps.verify_access_token", lambda _: claims)

    resp = raw_client.post("/me/sessions/current/remember", headers=_auth_headers())
    assert resp.status_code == 403
    assert resp.json()["detail"] == "recent_sign_in_required"


def test_revoked_session_401_and_other_user_404_and_keep_current(
    raw_client: TestClient,
    db_session: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    u1 = seed_user(db_session, U1_USER_ID, "u1@example.com")
    u2 = seed_user(db_session, U2_USER_ID, "u2@example.com")
    now_ts = time.time()

    # Create u2 session first.
    monkeypatch.setattr(
        "app.core.deps.verify_access_token",
        lambda _: _claims(u2, session_id="u2-sess", authenticated_at=now_ts),
    )
    assert raw_client.get("/me/sessions", headers=_auth_headers(UA_SAFARI_IOS)).status_code == 200
    u2_list = raw_client.get("/me/sessions", headers=_auth_headers(UA_SAFARI_IOS)).json()
    u2_row_id = u2_list[0]["id"]

    # Create two sessions for u1.
    monkeypatch.setattr(
        "app.core.deps.verify_access_token",
        lambda _: _claims(u1, session_id="u1-sess-a", authenticated_at=now_ts),
    )
    assert raw_client.get("/me/sessions", headers=_auth_headers(UA_CHROME_WIN)).status_code == 200

    monkeypatch.setattr(
        "app.core.deps.verify_access_token",
        lambda _: _claims(u1, session_id="u1-sess-b", authenticated_at=now_ts),
    )
    list_resp = raw_client.get("/me/sessions", headers=_auth_headers(UA_EDGE_MAC))
    assert list_resp.status_code == 200
    sessions = list_resp.json()
    assert len(sessions) == 2
    for item in sessions:
        assert set(item.keys()) == {
            "id",
            "browser",
            "os",
            "signed_in_at",
            "last_seen_at",
            "remembered",
            "current",
        }
        assert "u1-sess" not in str(item)

    # Cannot delete u2's session -> 404.
    assert (
        raw_client.delete(f"/me/sessions/{u2_row_id}", headers=_auth_headers()).status_code == 404
    )

    # keep_current=true revokes u1-sess-a and keeps u1-sess-b.
    assert (
        raw_client.delete("/me/sessions?keep_current=true", headers=_auth_headers()).status_code
        == 204
    )
    remaining = raw_client.get("/me/sessions", headers=_auth_headers()).json()
    assert len(remaining) == 1
    assert remaining[0]["current"] is True
    assert remaining[0]["browser"] == "Edge"
    assert remaining[0]["os"] == "macOS"

    # u1-sess-a now gets 401 while its token is still valid.
    monkeypatch.setattr(
        "app.core.deps.verify_access_token",
        lambda _: _claims(u1, session_id="u1-sess-a", authenticated_at=now_ts),
    )
    assert raw_client.get("/auth/session-status", headers=_auth_headers()).status_code == 401

    # DELETE /me/sessions/current revokes u1-sess-b.
    monkeypatch.setattr(
        "app.core.deps.verify_access_token",
        lambda _: _claims(u1, session_id="u1-sess-b", authenticated_at=now_ts),
    )
    assert raw_client.delete("/me/sessions/current", headers=_auth_headers()).status_code == 204
    assert raw_client.get("/auth/session-status", headers=_auth_headers()).status_code == 401


def test_one_login_activity_per_session(
    raw_client: TestClient,
    db_session: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    user = seed_user(db_session, TEST_USER_ID, "activity@example.com")
    now_ts = time.time()
    monkeypatch.setattr(
        "app.core.deps.verify_access_token",
        lambda _: _claims(user, session_id="sess-one", authenticated_at=now_ts),
    )
    assert raw_client.get("/auth/session-status", headers=_auth_headers()).status_code == 200
    assert raw_client.get("/auth/session-status", headers=_auth_headers()).status_code == 200
    logins = list(db_session.scalars(select(UserActivity).where(UserActivity.event == "login")))
    assert len(logins) == 1

    monkeypatch.setattr(
        "app.core.deps.verify_access_token",
        lambda _: _claims(user, session_id="sess-two", authenticated_at=now_ts),
    )
    assert raw_client.get("/auth/session-status", headers=_auth_headers()).status_code == 200
    logins = list(db_session.scalars(select(UserActivity).where(UserActivity.event == "login")))
    assert len(logins) == 2


def test_agent_session_list_and_sign_out_permissions(
    raw_client: TestClient,
    db_session: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    user = seed_user(db_session, TEST_USER_ID, "agent-sess@example.com")
    now_ts = time.time()
    monkeypatch.setattr(
        "app.core.deps.verify_access_token",
        lambda _: _claims(user, session_id="web-sess-1", authenticated_at=now_ts),
    )
    assert (
        raw_client.get("/auth/session-status", headers=_auth_headers(UA_CHROME_WIN)).status_code
        == 200
    )
    monkeypatch.setattr(
        "app.core.deps.verify_access_token",
        lambda _: _claims(user, session_id="web-sess-2", authenticated_at=now_ts),
    )
    assert (
        raw_client.get("/auth/session-status", headers=_auth_headers(UA_SAFARI_IOS)).status_code
        == 200
    )

    ro_row, ro_token = new_token(db_session, user.id, "ro", None, permission="read_only")
    rw_row, rw_token = new_token(db_session, user.id, "rw", None, permission="holdings_write")
    db_session.commit()

    # Read-only token can list, without `current`.
    list_resp = raw_client.get(
        "/agent/v1/sessions", headers={"Authorization": f"Bearer {ro_token}"}
    )
    assert list_resp.status_code == 200
    items = list_resp.json()
    assert len(items) == 2
    assert all("current" not in item for item in items)
    first_id = items[0]["id"]

    # Read-only token gets 403 holdings_write_required on delete.
    del_one_ro = raw_client.delete(
        f"/agent/v1/sessions/{first_id}", headers={"Authorization": f"Bearer {ro_token}"}
    )
    assert del_one_ro.status_code == 403
    assert del_one_ro.json()["detail"]["code"] == "holdings_write_required"

    del_all_ro = raw_client.delete(
        "/agent/v1/sessions", headers={"Authorization": f"Bearer {ro_token}"}
    )
    assert del_all_ro.status_code == 403
    assert del_all_ro.json()["detail"]["code"] == "holdings_write_required"

    # Holdings-write token can delete one and delete all; tokens unaffected.
    assert (
        raw_client.delete(
            f"/agent/v1/sessions/{first_id}", headers={"Authorization": f"Bearer {rw_token}"}
        ).status_code
        == 204
    )
    assert (
        raw_client.delete(
            "/agent/v1/sessions", headers={"Authorization": f"Bearer {rw_token}"}
        ).status_code
        == 204
    )
    assert (
        raw_client.get("/agent/v1/sessions", headers={"Authorization": f"Bearer {ro_token}"}).json()
        == []
    )
    db_session.refresh(ro_row)
    db_session.refresh(rw_row)
    assert ro_row.revoked_at is None
    assert rw_row.revoked_at is None
    assert isinstance(UUID(first_id), UUID)
    assert db_session.get(ApiToken, ro_row.id) is not None


def test_account_deletion_password_check_and_rate_limit(
    app_client: TestClient,
    db_session: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from decimal import Decimal

    from app.services import credit_ledger as ledger

    user = seed_user(db_session, TEST_USER_ID, "del@example.com")
    ledger.record_purchase(
        db_session,
        user_id=user.id,
        credits=Decimal("12.00"),
        transaction_id="txn-del-960",
        note="fixture",
    )
    db_session.commit()
    delete_mock = MagicMock(return_value=True)
    verify_mock = MagicMock(return_value=False)
    monkeypatch.setattr("app.routers.me.delete_auth_user", delete_mock)
    monkeypatch.setattr("app.routers.me.verify_user_password", verify_mock, raising=False)

    payload = {
        "confirm_email": user.email,
        "relinquish_cash": "12.00",
        "password": "wrong-password",
    }
    for _ in range(5):
        resp = app_client.post("/me/account-deletion", json=payload)
        assert resp.status_code == 403
        assert resp.json()["detail"] == "password_incorrect"
    db_session.refresh(user)
    assert user.credit_cash_balance == Decimal("12.00")
    assert verify_mock.call_count == 5
    delete_mock.assert_not_called()

    # Sixth attempt in 15 minutes returns 429 without calling verify_user_password again.
    sixth = app_client.post("/me/account-deletion", json=payload)
    assert sixth.status_code == 429
    db_session.refresh(user)
    assert user.credit_cash_balance == Decimal("12.00")
    assert verify_mock.call_count == 5
    delete_mock.assert_not_called()

    # Auth unavailable returns 502 and changes nothing (use a fresh user/rate bucket).
    from app.core.rate_limit import InMemoryBackend, set_backend

    set_backend(InMemoryBackend())
    verify_mock.side_effect = AuthProviderError("down")
    down_resp = app_client.post("/me/account-deletion", json=payload)
    assert down_resp.status_code == 502
    assert db_session.get(User, TEST_USER_ID) is not None

    # Redis down fails closed with 503.
    failing_backend = MagicMock()
    failing_backend.incr_with_ttl.side_effect = RateLimitUnavailable()
    set_backend(failing_backend)
    redis_down = app_client.post("/me/account-deletion", json=payload)
    assert redis_down.status_code == 503
    assert db_session.get(User, TEST_USER_ID) is not None
