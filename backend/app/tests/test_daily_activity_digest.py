"""Issue #973 acceptance contracts and backend unit/integration tests."""

from __future__ import annotations

from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import MagicMock
from uuid import uuid4

import pytest
from fastapi import Request
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.deps import current_principal
from app.core.timezones import ET
from app.models.api_audit_log import ApiAuditLog
from app.models.user import User
from app.models.user_activity import UserActivity
from app.tasks import API_QUIET_BEAT_ENTRIES, celery_app
from app.tests.conftest import TEST_USER_ID, seed_user


def _activity_rows(session: Session, event: str) -> list[UserActivity]:
    return list(session.scalars(select(UserActivity).where(UserActivity.event == event)))


def test_internal_public_page_records_activity_and_rejects_public_host(
    app_client: TestClient, db_session: Session
) -> None:
    vid = "11111111-2222-3333-4444-555555555555"
    res = app_client.post(
        "/internal/activity/public-page",
        json={"path": "/signup", "source": "Google", "visitor_id": vid},
        headers={"user-agent": "Mozilla/5.0 Chrome/130"},
    )
    assert res.status_code == 204
    [row] = _activity_rows(db_session, "public_page")
    assert row.user_id is None
    assert row.detail == {"path": "/signup", "source": "Google", "visitor_id": vid}
    assert row.user_agent == "Mozilla/5.0 Chrome/130"
    assert row.client_ip == "testclient"

    # Reject query strings in path and public Host / X-Forwarded-Host headers.
    bad_path = app_client.post(
        "/internal/activity/public-page",
        json={"path": "/signup?invite=secret", "source": None, "visitor_id": None},
    )
    assert bad_path.status_code == 422

    public_host = app_client.post(
        "/internal/activity/public-page",
        json={"path": "/pricing", "source": None, "visitor_id": None},
        headers={"host": "api.portfonia.com"},
    )
    assert public_host.status_code == 404

    forwarded_host = app_client.post(
        "/internal/activity/public-page",
        json={"path": "/pricing", "source": None, "visitor_id": None},
        headers={"x-forwarded-host": "portfonia.com"},
    )
    assert forwarded_host.status_code == 404


def test_web_signup_records_activity_with_visitor_id_and_rolls_back_on_failure(
    app_client: TestClient, db_session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    vid = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
    monkeypatch.setattr("app.routers.auth.verify_signup_solution", lambda _: True)
    monkeypatch.setattr("app.routers.auth.create_auth_user", lambda email, pw: str(uuid4()))
    monkeypatch.setattr("app.routers.auth.enqueue_account_verification", lambda _: None)

    ok = app_client.post(
        "/auth/signup",
        json={
            "altcha": "solved",
            "email": "newweb@example.com",
            "password": "correcthorsebattery",
            "tos_accepted": True,
            "locale": "en",
        },
        headers={
            "user-agent": "Mozilla/5.0 Safari/605",
            "x-portfonia-visitor-id": vid,
        },
    )
    assert ok.status_code == 201, ok.text
    [row] = _activity_rows(db_session, "web_signup")
    assert str(row.user_id) == ok.json()["id"]
    assert row.detail == {"visitor_id": vid}
    assert row.user_agent == "Mozilla/5.0 Safari/605"

    # Duplicate signup fails and must not record another web_signup row.
    dup = app_client.post(
        "/auth/signup",
        json={
            "altcha": "solved",
            "email": "newweb@example.com",
            "password": "correcthorsebattery",
            "tos_accepted": True,
            "locale": "en",
        },
        headers={"x-portfonia-visitor-id": vid},
    )
    assert dup.status_code == 400
    assert len(_activity_rows(db_session, "web_signup")) == 1


def test_login_records_visitor_id_when_header_present(
    db_session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    user = seed_user(db_session, TEST_USER_ID)
    user.auth_subject = str(uuid4())
    db_session.commit()
    claims = SimpleNamespace(
        sub=user.auth_subject,
        session_id="sess-visitor-1",
        authenticated_at=datetime.now(tz=ET).timestamp(),
    )
    monkeypatch.setattr("app.core.deps.verify_access_token", lambda _: claims)
    monkeypatch.setattr("app.core.deps.is_idle", lambda *a, **k: False)
    monkeypatch.setattr("app.core.deps.session_lifetime_expired", lambda *a, **k: False)
    monkeypatch.setattr("app.core.deps.touch_activity", lambda *a, **k: None)

    vid = "bbbbbbbb-cccc-dddd-eeee-ffffffffffff"
    req = Request(
        {
            "type": "http",
            "headers": [
                (b"authorization", b"Bearer valid"),
                (b"x-portfonia-visitor-id", vid.encode()),
            ],
        }
    )
    current_principal(req, db_session)
    [row] = _activity_rows(db_session, "login")
    assert row.detail == {"visitor_id": vid}


def test_acceptance_01_window_boundaries_and_scheduled_mailer(
    db_session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.tasks import activity_digest_tasks

    assert "daily-activity-digest" in celery_app.conf.beat_schedule
    assert API_QUIET_BEAT_ENTRIES["daily-activity-digest"] is False
    entry = celery_app.conf.beat_schedule["daily-activity-digest"]
    assert entry["schedule"].hour == {8}
    assert entry["schedule"].minute == {0}

    anchor = datetime(2026, 12, 30, 8, 0, tzinfo=ET)
    t_utc = anchor.astimezone(UTC)

    # Event at T - 24h -> current period only.
    db_session.add(
        UserActivity(
            occurred_at=t_utc - timedelta(hours=24),
            user_id=None,
            event="public_page",
            detail={"path": "/pricing", "source": None, "visitor_id": "vid-curr-boundary-0001"},
            client_ip="198.51.100.1",
            user_agent="Mozilla/5.0",
        )
    )
    # Event at T -> excluded.
    db_session.add(
        UserActivity(
            occurred_at=t_utc,
            user_id=None,
            event="public_page",
            detail={"path": "/pricing", "source": None, "visitor_id": "vid-at-t-excluded-0001"},
            client_ip="198.51.100.2",
            user_agent="Mozilla/5.0",
        )
    )
    # Event at T - 24h - 1s -> previous period only.
    db_session.add(
        UserActivity(
            occurred_at=t_utc - timedelta(hours=24, seconds=1),
            user_id=None,
            event="public_page",
            detail={"path": "/about", "source": None, "visitor_id": "vid-prev-boundary-0001"},
            client_ip="198.51.100.3",
            user_agent="Mozilla/5.0",
        )
    )
    db_session.commit()

    @contextmanager
    def _session_factory():  # type: ignore[no-untyped-def]
        yield db_session

    sent = MagicMock(return_value=True)
    monkeypatch.setattr("app.core.database.SessionLocal", _session_factory)
    monkeypatch.setattr(activity_digest_tasks, "send_ops_alert", sent)

    result = activity_digest_tasks.send_daily_activity_digest(anchor_iso=anchor.isoformat())
    assert result == "sent"
    sent.assert_called_once()
    kwargs = sent.call_args.kwargs
    args = sent.call_args.args
    assert kwargs.get("severity") == "INFO"
    body = args[1] if len(args) > 1 else kwargs["body"]
    # Current window has 1 IP (198.51.*.1), previous window has 1 IP (198.51.*.3), T is excluded.
    assert "198.51.*.1" in body
    assert "198.51.*.2" not in body
    assert "198.51.*.3" not in body


def test_acceptance_02_shared_ip_two_browsers_conversion_by_source(db_session: Session) -> None:
    from app.services.activity_digest import (
        build_daily_activity_digest,
        render_daily_activity_digest,
    )

    anchor = datetime(2026, 12, 30, 8, 0, tzinfo=ET)
    t0 = anchor - timedelta(hours=10)
    shared_ip = "203.0.113.10"
    vid_google = "vid-browser-google-0001"
    vid_direct = "vid-browser-direct-0002"

    new_user = User(
        id=uuid4(),
        auth_provider="supabase",
        auth_subject=str(uuid4()),
        email="converter@example.com",
        status="active",
        locale="en",
        base_currency="USD",
        report_cadence="none",
        created_at=t0 + timedelta(minutes=5),
    )
    db_session.add(new_user)
    db_session.flush()

    db_session.add_all(
        [
            # Browser 1: Google landing + repeat page view + web_signup + auto-login.
            UserActivity(
                occurred_at=t0,
                user_id=None,
                event="public_page",
                detail={"path": "/", "source": "Google", "visitor_id": vid_google},
                client_ip=shared_ip,
                user_agent="Mozilla/5.0 Chrome/130",
            ),
            UserActivity(
                occurred_at=t0 + timedelta(minutes=2),
                user_id=None,
                event="public_page",
                detail={"path": "/signup", "source": None, "visitor_id": vid_google},
                client_ip=shared_ip,
                user_agent="Mozilla/5.0 Chrome/130",
            ),
            UserActivity(
                occurred_at=t0 + timedelta(minutes=5),
                user_id=new_user.id,
                event="web_signup",
                detail={"visitor_id": vid_google},
                client_ip=shared_ip,
                user_agent="Mozilla/5.0 Chrome/130",
            ),
            UserActivity(
                occurred_at=t0 + timedelta(minutes=5, seconds=2),
                user_id=new_user.id,
                event="login",
                detail={"visitor_id": vid_google},
                client_ip=shared_ip,
                user_agent="Mozilla/5.0 Chrome/130",
            ),
            # Browser 2: same IP, direct landing, leaves without signup.
            UserActivity(
                occurred_at=t0 + timedelta(minutes=1),
                user_id=None,
                event="public_page",
                detail={"path": "/pricing", "source": None, "visitor_id": vid_direct},
                client_ip=shared_ip,
                user_agent="Mozilla/5.0 Firefox/130",
            ),
        ]
    )
    db_session.commit()

    digest = build_daily_activity_digest(db_session, anchor=anchor)
    curr = digest.current
    assert curr.distinct_ips_overall == 1
    assert curr.likely_human_web_ips == 1
    assert curr.signed_out_ips == 1
    assert curr.signup_page_ips == 1
    assert curr.new_web_accounts == 1
    assert curr.conversion.eligible == 2
    assert curr.conversion.converted == 1
    assert curr.conversion.rate_text == "50%"
    by_source = {row.source: row for row in curr.conversion.by_source}
    assert by_source["Google"].eligible == 1
    assert by_source["Google"].converted == 1
    assert by_source["Google"].rate_text == "100%"
    assert by_source["Direct/unknown"].eligible == 1
    assert by_source["Direct/unknown"].converted == 0
    assert by_source["Direct/unknown"].rate_text == "0%"

    _, body = render_daily_activity_digest(digest)
    assert vid_google not in body
    assert vid_direct not in body


def test_acceptance_03_crawler_existing_login_and_agent_signup(db_session: Session) -> None:
    from app.services.activity_digest import build_daily_activity_digest

    anchor = datetime(2026, 12, 30, 8, 0, tzinfo=ET)
    t0 = anchor - timedelta(hours=6)

    existing_user = User(
        id=uuid4(),
        auth_provider="supabase",
        auth_subject=str(uuid4()),
        email="existing@example.com",
        status="active",
        locale="en",
        base_currency="USD",
        report_cadence="none",
        created_at=anchor - timedelta(days=10),
    )
    agent_user = User(
        id=uuid4(),
        auth_provider="supabase",
        auth_subject=str(uuid4()),
        email="agentnew@example.com",
        status="active",
        locale="en",
        base_currency="USD",
        report_cadence="none",
        created_at=t0 + timedelta(minutes=10),
    )
    db_session.add_all([existing_user, agent_user])
    db_session.flush()

    db_session.add_all(
        [
            # Suspected crawler.
            UserActivity(
                occurred_at=t0,
                user_id=None,
                event="public_page",
                detail={"path": "/pricing", "source": None, "visitor_id": None},
                client_ip="66.249.66.1",
                user_agent="Mozilla/5.0 (compatible; Googlebot/2.1; +http://www.google.com/bot.html)",
            ),
            # Existing user visits public page then logs in -> disqualified from eligible Web visitors.
            UserActivity(
                occurred_at=t0 + timedelta(minutes=1),
                user_id=None,
                event="public_page",
                detail={"path": "/login", "source": "Google", "visitor_id": "vid-existing-user-01"},
                client_ip="198.51.100.40",
                user_agent="Mozilla/5.0 Chrome/130",
            ),
            UserActivity(
                occurred_at=t0 + timedelta(minutes=2),
                user_id=existing_user.id,
                event="login",
                detail={"visitor_id": "vid-existing-user-01"},
                client_ip="198.51.100.40",
                user_agent="Mozilla/5.0 Chrome/130",
            ),
            # Direct Agent signup marker.
            UserActivity(
                occurred_at=t0 + timedelta(minutes=10),
                user_id=agent_user.id,
                event="token",
                detail={
                    "action": "create",
                    "permission": "holdings_write",
                    "source": "agent_signup",
                },
                client_ip="203.0.113.99",
                user_agent="AgentClient/1.0",
            ),
        ]
    )
    db_session.add(
        ApiAuditLog(
            occurred_at=t0 + timedelta(minutes=10),
            user_id=agent_user.id,
            endpoint="/agent/v1/signup",
            params={},
            status_code=201,
            item_count=None,
            client_ip="203.0.113.99",
            user_agent="AgentClient/1.0",
        )
    )
    db_session.commit()

    digest = build_daily_activity_digest(db_session, anchor=anchor)
    curr = digest.current
    assert curr.conversion.eligible == 0
    assert curr.conversion.converted == 0
    assert curr.conversion.rate_text == "N/A"
    assert curr.suspected_crawler_ips == 1
    assert curr.new_agent_accounts == 1
    assert curr.new_web_accounts == 0
    assert curr.active_existing_accounts == 1
    assert curr.agent_calls == 1


def test_acceptance_04_web_30min_split_agent_span_and_cross_channel_dedup(
    db_session: Session,
) -> None:
    from app.services.activity_digest import build_daily_activity_digest

    anchor = datetime(2026, 12, 30, 8, 0, tzinfo=ET)
    day = datetime(2026, 12, 29, 0, 0, tzinfo=ET)

    user = User(
        id=uuid4(),
        auth_provider="supabase",
        auth_subject=str(uuid4()),
        email="dual@example.com",
        status="active",
        locale="en",
        base_currency="USD",
        report_cadence="none",
        created_at=anchor - timedelta(days=5),
    )
    db_session.add(user)
    db_session.flush()

    ip = "198.51.100.77"
    db_session.add_all(
        [
            UserActivity(
                occurred_at=day.replace(hour=9, minute=0),
                user_id=user.id,
                event="page_view",
                detail={"path": "/portfolio"},
                client_ip=ip,
                user_agent="Mozilla/5.0",
            ),
            UserActivity(
                occurred_at=day.replace(hour=9, minute=10),
                user_id=user.id,
                event="page_view",
                detail={"path": "/holdings"},
                client_ip=ip,
                user_agent="Mozilla/5.0",
            ),
            UserActivity(
                occurred_at=day.replace(hour=9, minute=40),
                user_id=user.id,
                event="page_view",
                detail={"path": "/reports"},
                client_ip=ip,
                user_agent="Mozilla/5.0",
            ),
        ]
    )
    db_session.add_all(
        [
            ApiAuditLog(
                occurred_at=day.replace(hour=9, minute=0),
                user_id=user.id,
                endpoint="/agent/v1/account",
                params={},
                status_code=200,
                client_ip=ip,
                user_agent="Agent/1.0",
            ),
            ApiAuditLog(
                occurred_at=day.replace(hour=15, minute=0),
                user_id=user.id,
                endpoint="/agent/v1/holdings",
                params={},
                status_code=200,
                client_ip=ip,
                user_agent="Agent/1.0",
            ),
        ]
    )
    db_session.commit()

    digest = build_daily_activity_digest(db_session, anchor=anchor)
    curr = digest.current
    assert curr.web_active_accounts == 1
    assert curr.agent_active_accounts == 1
    assert curr.total_active_accounts == 1
    assert curr.active_existing_accounts == 1

    web_rows = [r for r in digest.detail_rows if r.channel == "Web"]
    assert len(web_rows) == 2
    assert [(r.count, r.span_seconds) for r in web_rows] == [(2, 600), (1, 0)]

    agent_rows = [r for r in digest.detail_rows if r.channel == "Agent"]
    assert len(agent_rows) == 1
    assert (agent_rows[0].count, agent_rows[0].span_seconds) == (2, 6 * 3600)


def test_acceptance_05_email_and_ip_masking_and_row_distinction(db_session: Session) -> None:
    from app.services.activity_digest import (
        build_daily_activity_digest,
        mask_email,
        mask_ip,
        render_daily_activity_digest,
    )

    assert mask_email("alexander@example.com") == "ale***der@example.com"
    assert mask_email("abcdef@example.com") == "abcdef@example.com"
    assert mask_ip("23.45.67.12") == "23.45.*.12"
    masked_v6 = mask_ip("2001:db8:85a3:0:0:8a2e:370:7334")
    assert "8a2e" not in masked_v6 and "7334" not in masked_v6

    anchor = datetime(2026, 12, 30, 8, 0, tzinfo=ET)
    t0 = anchor - timedelta(hours=3)
    u1 = User(
        id=uuid4(),
        auth_provider="supabase",
        auth_subject=str(uuid4()),
        email="alexander@example.com",
        status="active",
        locale="en",
        base_currency="USD",
        report_cadence="none",
        created_at=anchor - timedelta(days=2),
    )
    u2 = User(
        id=uuid4(),
        auth_provider="supabase",
        auth_subject=str(uuid4()),
        email="abcdef@example.com",
        status="active",
        locale="en",
        base_currency="USD",
        report_cadence="none",
        created_at=anchor - timedelta(days=2),
    )
    db_session.add_all([u1, u2])
    db_session.flush()
    db_session.add_all(
        [
            UserActivity(
                occurred_at=t0,
                user_id=u1.id,
                event="page_view",
                detail={"path": "/portfolio"},
                client_ip="23.45.67.12",
                user_agent="Mozilla/5.0",
            ),
            UserActivity(
                occurred_at=t0 + timedelta(minutes=1),
                user_id=u2.id,
                event="page_view",
                detail={"path": "/portfolio"},
                client_ip="2001:db8:85a3:0:0:8a2e:370:7334",
                user_agent="Mozilla/5.0",
            ),
            UserActivity(
                occurred_at=t0 + timedelta(minutes=2),
                user_id=None,
                event="public_page",
                detail={"path": "/", "source": None, "visitor_id": "vid-anon-human-0001"},
                client_ip="198.51.100.5",
                user_agent="Mozilla/5.0",
            ),
            UserActivity(
                occurred_at=t0 + timedelta(minutes=3),
                user_id=None,
                event="public_page",
                detail={"path": "/", "source": None, "visitor_id": None},
                client_ip="66.249.66.2",
                user_agent="GPTBot/1.0",
            ),
        ]
    )
    db_session.commit()

    digest = build_daily_activity_digest(db_session, anchor=anchor)
    _, body = render_daily_activity_digest(digest)
    assert "ale***der@example.com" in body
    assert "alexander@example.com" not in body
    assert "abcdef@example.com" in body
    assert "23.45.*.12" in body
    assert "23.45.67.12" not in body
    assert "8a2e" not in body
    assert "GPTBot" in body
    assert "anonymous" in body.lower()
    assert "vid-anon-human-0001" not in body
