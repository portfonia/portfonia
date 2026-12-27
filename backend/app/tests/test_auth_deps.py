"""current_principal JWT auth (Ring 1-B design.md §6.5, B-UAT-9/10)."""

from __future__ import annotations

import time
import uuid
from collections.abc import Iterator
from datetime import date

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.database import get_session
from app.core.deps import current_principal
from app.main import app
from app.models.user import User
from app.services.auth_provider import AccessTokenClaims, InvalidAccessToken
from app.tests.conftest import TEST_USER_ID, U1_USER_ID, U2_USER_ID


def _unauthenticated_client(db_session: Session) -> Iterator[TestClient]:
    def _override_session() -> Iterator[Session]:
        yield db_session

    app.dependency_overrides[get_session] = _override_session
    app.dependency_overrides.pop(current_principal, None)
    try:
        yield TestClient(app)
    finally:
        app.dependency_overrides.clear()


@pytest.fixture
def raw_client(db_session: Session) -> Iterator[TestClient]:
    yield from _unauthenticated_client(db_session)


def _add_user(
    session: Session,
    *,
    user_id: uuid.UUID,
    email: str,
    auth_subject: str,
) -> User:
    row = User(
        id=user_id,
        auth_provider="supabase",
        auth_subject=auth_subject,
        email=email,
        status="active",
        locale="zh",
        base_currency="USD",
        report_cadence="mwf",
    )
    session.add(row)
    session.flush()
    return row


def test_verify_access_token_rejects_legacy_hs256() -> None:
    """New Supabase projects sign with ES256/RS256 JWKS. HS256 (the 2026-05
    JWT_SECRET plan) must not be accepted — Ring 1-B §6.5."""
    import inspect

    from app.core.config import Settings
    from app.services.auth_provider import verify_access_token

    source = inspect.getsource(verify_access_token)
    assert 'algorithms=["ES256", "RS256"]' in source
    assert "JWT_SECRET" not in Settings.model_fields


def test_get_current_user_id_hard_fails() -> None:
    from app.core.deps import get_current_user_id

    with pytest.raises(RuntimeError, match="current_principal"):
        get_current_user_id()


def test_holdings_without_token_is_401(raw_client: TestClient) -> None:
    resp = raw_client.get("/holdings")
    assert resp.status_code == 401


def test_reports_without_token_is_401(raw_client: TestClient) -> None:
    resp = raw_client.get("/reports")
    assert resp.status_code == 401


def test_forged_bearer_token_is_401(
    raw_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    def _reject(_token: str) -> AccessTokenClaims:
        raise InvalidAccessToken("bad signature")

    monkeypatch.setattr("app.core.deps.verify_access_token", _reject)
    resp = raw_client.get("/holdings", headers={"Authorization": "Bearer forged.token"})
    assert resp.status_code == 401


def test_expired_token_is_401(raw_client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    def _reject(_token: str) -> AccessTokenClaims:
        raise InvalidAccessToken("expired")

    monkeypatch.setattr("app.core.deps.verify_access_token", _reject)
    resp = raw_client.get("/holdings", headers={"Authorization": "Bearer expired.token"})
    assert resp.status_code == 401


def test_known_sub_without_users_row_is_401_and_does_not_insert(
    raw_client: TestClient, db_session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Hard constraint (§6.9): never auto-create a users row from a valid sub."""
    sub = str(uuid.uuid4())

    def _ok(_token: str) -> AccessTokenClaims:
        return AccessTokenClaims(
            authenticated_at=time.time(),
            sub=sub,
            email="stranger@example.com",
            session_id="session-x",
        )

    monkeypatch.setattr("app.core.deps.verify_access_token", _ok)
    before = db_session.execute(select(func.count()).select_from(User)).scalar_one()

    resp = raw_client.get("/holdings", headers={"Authorization": "Bearer valid-but-unknown"})
    assert resp.status_code == 401

    db_session.expire_all()
    after = db_session.execute(select(func.count()).select_from(User)).scalar_one()
    assert after == before
    assert (
        db_session.execute(select(User).where(User.auth_subject == sub)).scalar_one_or_none()
        is None
    )


def test_valid_token_with_users_row_returns_own_holdings(
    raw_client: TestClient, db_session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    sub = "supabase-sub-u1"
    _add_user(db_session, user_id=TEST_USER_ID, email="u1@example.com", auth_subject=sub)

    def _ok(_token: str) -> AccessTokenClaims:
        return AccessTokenClaims(
            authenticated_at=time.time(), sub=sub, email="u1@example.com", session_id="session-u1"
        )

    monkeypatch.setattr("app.core.deps.verify_access_token", _ok)
    resp = raw_client.get("/holdings", headers={"Authorization": "Bearer good.token"})
    assert resp.status_code == 200


def test_active_session_within_idle_window_stays_authenticated(
    raw_client: TestClient, db_session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """issue #235: two requests inside the 15-minute idle window both succeed,
    and the second extends the window rather than being measured against
    the first request's timestamp."""
    from app.core import idle_activity

    sub = "supabase-sub-idle-active"
    _add_user(db_session, user_id=TEST_USER_ID, email="idle-active@example.com", auth_subject=sub)

    def _ok(_token: str) -> AccessTokenClaims:
        return AccessTokenClaims(
            authenticated_at=1_000.0,
            sub=sub,
            email="idle-active@example.com",
            session_id="session-idle-active",
        )

    monkeypatch.setattr("app.core.deps.verify_access_token", _ok)

    # A mutable "current time" rather than an iterator: unrelated library
    # code (e.g. httpx's cookiejar) also calls time.time() during a
    # request, so a call-counted iterator would exhaust on the wrong call.
    clock = {"now": 1_000.0}
    monkeypatch.setattr("app.core.idle_activity.time.time", lambda: clock["now"])

    first = raw_client.get("/holdings", headers={"Authorization": "Bearer good.token"})
    clock["now"] = 1_000.0 + idle_activity.IDLE_TIMEOUT_SECONDS - 1
    second = raw_client.get("/holdings", headers={"Authorization": "Bearer good.token"})
    assert first.status_code == 200
    assert second.status_code == 200


def test_idle_session_beyond_window_is_401(
    raw_client: TestClient, db_session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """issue #235: a token that is still cryptographically valid is rejected
    once 15+ minutes pass with no request — the actual server-side
    enforcement the frontend timer alone could never provide."""
    from app.core import idle_activity

    sub = "supabase-sub-idle-expired"
    _add_user(db_session, user_id=TEST_USER_ID, email="idle-expired@example.com", auth_subject=sub)

    def _ok(_token: str) -> AccessTokenClaims:
        return AccessTokenClaims(
            authenticated_at=1_000.0,
            sub=sub,
            email="idle-expired@example.com",
            session_id="session-idle-expired",
        )

    monkeypatch.setattr("app.core.deps.verify_access_token", _ok)

    clock = {"now": 1_000.0}
    monkeypatch.setattr("app.core.idle_activity.time.time", lambda: clock["now"])

    first = raw_client.get("/holdings", headers={"Authorization": "Bearer good.token"})
    clock["now"] = 1_000.0 + idle_activity.IDLE_TIMEOUT_SECONDS + 1
    second = raw_client.get("/holdings", headers={"Authorization": "Bearer good.token"})
    assert first.status_code == 200
    assert second.status_code == 401


def test_relogin_after_idle_401_succeeds_immediately(
    raw_client: TestClient, db_session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """PR #240 review round 1 (blacktomb42) ship-blocker: after an idle
    401, a real re-login must work right away, not stay 401 until the 24h
    GC TTL. The old token (session-old) is idle-rejected; a fresh token
    for the same user under a genuinely *different* session_id
    (session-new — what a real new login gets) succeeds and resets the
    window.

    Round 3 (blacktomb42) caught the sequel bug: with a single Redis key
    per user_id (round 2's design), the re-login's touch_activity call
    overwrote that one key with the new session's fresh timestamp — so
    replaying the OLD token afterward found a fresh-looking record under
    the same key and was waved through too, resurrecting a session that
    should have stayed dead until its own JWT expired (jwt_exp=3600s).
    Keying by (user_id, session_id) instead means the old session's own
    key is untouched by the new login and still reads as idle on its own
    terms — asserted below by replaying old.token one more time after the
    re-login succeeds."""
    from app.core import idle_activity

    sub = "supabase-sub-relogin"
    _add_user(db_session, user_id=TEST_USER_ID, email="relogin@example.com", auth_subject=sub)

    def _old_token(_token: str) -> AccessTokenClaims:
        return AccessTokenClaims(
            authenticated_at=1_000.0, sub=sub, email="relogin@example.com", session_id="session-old"
        )

    monkeypatch.setattr("app.core.deps.verify_access_token", _old_token)
    clock = {"now": 1_000.0}
    monkeypatch.setattr("app.core.idle_activity.time.time", lambda: clock["now"])

    first = raw_client.get("/holdings", headers={"Authorization": "Bearer old.token"})
    assert first.status_code == 200

    clock["now"] = 1_000.0 + idle_activity.IDLE_TIMEOUT_SECONDS + 1
    idle = raw_client.get("/holdings", headers={"Authorization": "Bearer old.token"})
    assert idle.status_code == 401

    def _new_token(_token: str) -> AccessTokenClaims:
        return AccessTokenClaims(
            authenticated_at=clock["now"],
            sub=sub,
            email="relogin@example.com",
            session_id="session-new",
        )

    monkeypatch.setattr("app.core.deps.verify_access_token", _new_token)
    relogin = raw_client.get("/holdings", headers={"Authorization": "Bearer new.token"})
    assert relogin.status_code == 200

    monkeypatch.setattr("app.core.deps.verify_access_token", _old_token)
    old_replayed_after_relogin = raw_client.get(
        "/holdings", headers={"Authorization": "Bearer old.token"}
    )
    assert old_replayed_after_relogin.status_code == 401


def test_silent_refresh_of_same_session_does_not_reset_idle_window(
    raw_client: TestClient, db_session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """PR #240 review round 2 (blacktomb42) ship-blocker: round 1 fixed the
    relogin case by comparing the token's `iat`, but Supabase's client SDK
    silently refreshes the access token on a background timer as long as a
    tab stays open — same session_id, new `iat` — independent of any user
    interaction. That made an unattended overnight tab look freshly active
    on the next request, exactly the case issue #235 was filed for. A
    refreshed token presenting the SAME session_id after the idle window
    has elapsed must still 401 — no free pass just because the token
    itself is newer."""
    sub = "supabase-sub-silent-refresh"
    _add_user(
        db_session, user_id=TEST_USER_ID, email="silent-refresh@example.com", auth_subject=sub
    )

    def _token(_token: str) -> AccessTokenClaims:
        return AccessTokenClaims(
            authenticated_at=1_000.0,
            sub=sub,
            email="silent-refresh@example.com",
            session_id="session-same",
        )

    monkeypatch.setattr("app.core.deps.verify_access_token", _token)
    clock = {"now": 1_000.0}
    monkeypatch.setattr("app.core.idle_activity.time.time", lambda: clock["now"])

    first = raw_client.get("/holdings", headers={"Authorization": "Bearer t.token"})
    assert first.status_code == 200

    # A silent background refresh happens well past the idle window — same
    # session_id, but the user never actually touched the app again.
    from app.core import idle_activity

    clock["now"] = 1_000.0 + idle_activity.IDLE_TIMEOUT_SECONDS + 1
    refreshed = raw_client.get("/holdings", headers={"Authorization": "Bearer t.refreshed"})
    assert refreshed.status_code == 401


def test_active_session_within_lifetime_window_stays_authenticated(
    raw_client: TestClient, db_session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """issue #236: repeated activity that stays within both the idle window
    and the 8-hour absolute cap keeps succeeding, right up to just under
    the cap — the lifetime check does not fire early."""
    from app.core import idle_activity

    sub = "supabase-sub-lifetime-active"
    _add_user(
        db_session, user_id=TEST_USER_ID, email="lifetime-active@example.com", auth_subject=sub
    )

    def _ok(_token: str) -> AccessTokenClaims:
        return AccessTokenClaims(
            authenticated_at=1_000.0,
            sub=sub,
            email="lifetime-active@example.com",
            session_id="session-lifetime-active",
        )

    monkeypatch.setattr("app.core.deps.verify_access_token", _ok)
    clock = {"now": 1_000.0}
    monkeypatch.setattr("app.core.idle_activity.time.time", lambda: clock["now"])

    first = raw_client.get("/holdings", headers={"Authorization": "Bearer good.token"})
    assert first.status_code == 200

    # Stay active often enough to never trip the idle check, right up to
    # just under the absolute cap.
    step = idle_activity.IDLE_TIMEOUT_SECONDS - 60
    last_status = first.status_code
    while clock["now"] < 1_000.0 + idle_activity.ABSOLUTE_SESSION_LIFETIME_SECONDS - step:
        clock["now"] += step
        last_status = raw_client.get(
            "/holdings", headers={"Authorization": "Bearer good.token"}
        ).status_code
    assert last_status == 200


def test_session_beyond_lifetime_window_is_401_even_when_not_idle(
    raw_client: TestClient, db_session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """issue #236: the absolute cap fires past 8h regardless of activity —
    the request just before the cap keeps the idle window fresh (well
    under 15 minutes old), but the cap rejects anyway. This is the case
    the idle-only enforcement in #235 could never catch."""
    from app.core import idle_activity

    sub = "supabase-sub-lifetime-expired"
    _add_user(
        db_session, user_id=TEST_USER_ID, email="lifetime-expired@example.com", auth_subject=sub
    )

    def _ok(_token: str) -> AccessTokenClaims:
        return AccessTokenClaims(
            authenticated_at=1_000.0,
            sub=sub,
            email="lifetime-expired@example.com",
            session_id="session-lifetime-expired",
        )

    monkeypatch.setattr("app.core.deps.verify_access_token", _ok)
    clock = {"now": 1_000.0}
    monkeypatch.setattr("app.core.idle_activity.time.time", lambda: clock["now"])

    first = raw_client.get("/holdings", headers={"Authorization": "Bearer good.token"})
    assert first.status_code == 200

    # Advance in small steps, each well within the idle window, so the
    # idle check alone would never reject this — only the absolute cap can.
    step = idle_activity.IDLE_TIMEOUT_SECONDS - 60
    while clock["now"] < 1_000.0 + idle_activity.ABSOLUTE_SESSION_LIFETIME_SECONDS:
        clock["now"] += step
        raw_client.get("/holdings", headers={"Authorization": "Bearer good.token"})

    clock["now"] += 1
    beyond_cap = raw_client.get("/holdings", headers={"Authorization": "Bearer good.token"})
    assert beyond_cap.status_code == 401


def test_relogin_after_lifetime_401_succeeds_immediately(
    raw_client: TestClient, db_session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """issue #236: a real re-login (new session_id) is never blocked by a
    prior session's expired lifetime marker — mirrors #235's equivalent
    idle test."""
    from app.core import idle_activity

    sub = "supabase-sub-lifetime-relogin"
    _add_user(
        db_session, user_id=TEST_USER_ID, email="lifetime-relogin@example.com", auth_subject=sub
    )

    def _old_token(_token: str) -> AccessTokenClaims:
        return AccessTokenClaims(
            authenticated_at=1_000.0,
            sub=sub,
            email="lifetime-relogin@example.com",
            session_id="session-lifetime-old",
        )

    monkeypatch.setattr("app.core.deps.verify_access_token", _old_token)
    clock = {"now": 1_000.0}
    monkeypatch.setattr("app.core.idle_activity.time.time", lambda: clock["now"])

    first = raw_client.get("/holdings", headers={"Authorization": "Bearer old.token"})
    assert first.status_code == 200

    clock["now"] = 1_000.0 + idle_activity.ABSOLUTE_SESSION_LIFETIME_SECONDS + 1
    expired = raw_client.get("/holdings", headers={"Authorization": "Bearer old.token"})
    assert expired.status_code == 401

    def _new_token(_token: str) -> AccessTokenClaims:
        return AccessTokenClaims(
            authenticated_at=clock["now"],
            sub=sub,
            email="lifetime-relogin@example.com",
            session_id="session-lifetime-new",
        )

    monkeypatch.setattr("app.core.deps.verify_access_token", _new_token)
    relogin = raw_client.get("/holdings", headers={"Authorization": "Bearer new.token"})
    assert relogin.status_code == 200


def test_session_status_endpoint_valid_session_is_200(
    raw_client: TestClient, db_session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """issue #236: GET /auth/session-status is a thin current_principal
    probe — 200 with Advanced access for a valid, non-idle session. Split into three separate cases
    (PR #432 review, blacktomb42) matching the issue's own Contract
    constraints wording, rather than one combined test."""
    sub = "supabase-sub-session-status-valid"
    _add_user(
        db_session, user_id=TEST_USER_ID, email="session-status-valid@example.com", auth_subject=sub
    )

    def _ok(_token: str) -> AccessTokenClaims:
        return AccessTokenClaims(
            authenticated_at=time.time(),
            sub=sub,
            email="session-status-valid@example.com",
            session_id="session-status-valid",
        )

    monkeypatch.setattr("app.core.deps.verify_access_token", _ok)
    resp = raw_client.get("/auth/session-status", headers={"Authorization": "Bearer good.token"})
    assert resp.status_code == 200
    assert resp.json() == {"advanced": False, "jade": False, "remembered": False}


def test_session_status_endpoint_no_token_is_401(raw_client: TestClient) -> None:
    resp = raw_client.get("/auth/session-status")
    assert resp.status_code == 401


def test_session_status_endpoint_idle_expired_is_401(
    raw_client: TestClient, db_session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.core import idle_activity

    sub = "supabase-sub-session-status-idle"
    _add_user(
        db_session, user_id=TEST_USER_ID, email="session-status-idle@example.com", auth_subject=sub
    )

    def _ok(_token: str) -> AccessTokenClaims:
        return AccessTokenClaims(
            authenticated_at=1_000.0,
            sub=sub,
            email="session-status-idle@example.com",
            session_id="session-status-idle",
        )

    monkeypatch.setattr("app.core.deps.verify_access_token", _ok)
    clock = {"now": 1_000.0}
    monkeypatch.setattr("app.core.idle_activity.time.time", lambda: clock["now"])

    raw_client.get("/auth/session-status", headers={"Authorization": "Bearer good.token"})
    clock["now"] = 1_000.0 + idle_activity.IDLE_TIMEOUT_SECONDS + 1
    resp = raw_client.get("/auth/session-status", headers={"Authorization": "Bearer good.token"})
    assert resp.status_code == 401


def test_session_status_endpoint_lifetime_expired_is_401(
    raw_client: TestClient, db_session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.core import idle_activity

    sub = "supabase-sub-session-status-lifetime"
    _add_user(
        db_session,
        user_id=TEST_USER_ID,
        email="session-status-lifetime@example.com",
        auth_subject=sub,
    )

    def _ok(_token: str) -> AccessTokenClaims:
        return AccessTokenClaims(
            authenticated_at=1_000.0,
            sub=sub,
            email="session-status-lifetime@example.com",
            session_id="session-status-lifetime",
        )

    monkeypatch.setattr("app.core.deps.verify_access_token", _ok)
    clock = {"now": 1_000.0}
    monkeypatch.setattr("app.core.idle_activity.time.time", lambda: clock["now"])

    raw_client.get("/auth/session-status", headers={"Authorization": "Bearer good.token"})
    clock["now"] = 1_000.0 + idle_activity.ABSOLUTE_SESSION_LIFETIME_SECONDS + 1
    resp = raw_client.get("/auth/session-status", headers={"Authorization": "Bearer good.token"})
    assert resp.status_code == 401


def test_u2_cannot_read_u1_report(
    raw_client: TestClient, db_session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """B-UAT-10: valid token, other user's report_id → 404, same as unknown id."""
    from app.models.report import Report

    _add_user(db_session, user_id=U1_USER_ID, email="u1@example.com", auth_subject="sub-u1")
    _add_user(db_session, user_id=U2_USER_ID, email="u2@example.com", auth_subject="sub-u2")
    report = Report(
        user_id=U1_USER_ID,
        report_date=date(2026, 8, 19),
        report_type="incremental",
        session_node="after_close",
        status="success",
        report_md="# u1",
    )
    db_session.add(report)
    db_session.flush()

    def _as_u2(_token: str) -> AccessTokenClaims:
        return AccessTokenClaims(
            authenticated_at=time.time(),
            sub="sub-u2",
            email="u2@example.com",
            session_id="session-u2",
        )

    monkeypatch.setattr("app.core.deps.verify_access_token", _as_u2)
    other = raw_client.get(f"/reports/{report.id}", headers={"Authorization": "Bearer u2.token"})
    missing = raw_client.get(
        f"/reports/{uuid.uuid4()}", headers={"Authorization": "Bearer u2.token"}
    )
    assert other.status_code == 404
    assert missing.status_code == 404
    assert other.json() == missing.json()


def test_old_session_without_redis_records_is_401(
    raw_client: TestClient,
    db_session: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.core import idle_activity

    sub = "supabase-sub-old-empty"
    _add_user(db_session, user_id=TEST_USER_ID, email="old-empty@example.com", auth_subject=sub)
    clock = {"now": 100_000.0}
    backend = idle_activity.InMemoryBackend()
    idle_activity.set_backend(backend)
    monkeypatch.setattr("app.core.idle_activity.time.time", lambda: clock["now"])
    monkeypatch.setattr(
        "app.core.deps.verify_access_token",
        lambda _: AccessTokenClaims(
            sub=sub,
            session_id="same-session",
            authenticated_at=clock["now"] - 9 * 3600,
        ),
    )
    assert backend._data == {}
    response = raw_client.get("/holdings", headers={"Authorization": "Bearer old.token"})
    assert response.status_code == 401


def test_recent_session_without_redis_records_is_200(
    raw_client: TestClient,
    db_session: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.core import idle_activity

    sub = "supabase-sub-recent-empty"
    _add_user(db_session, user_id=TEST_USER_ID, email="recent-empty@example.com", auth_subject=sub)
    clock = {"now": 100_000.0}
    backend = idle_activity.InMemoryBackend()
    idle_activity.set_backend(backend)
    monkeypatch.setattr("app.core.idle_activity.time.time", lambda: clock["now"])
    monkeypatch.setattr(
        "app.core.deps.verify_access_token",
        lambda _: AccessTokenClaims(
            sub=sub,
            session_id="same-session",
            authenticated_at=clock["now"] - 3600,
        ),
    )
    assert backend._data == {}
    response = raw_client.get("/holdings", headers={"Authorization": "Bearer recent.token"})
    assert response.status_code == 200
