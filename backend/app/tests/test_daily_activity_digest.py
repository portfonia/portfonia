"""Issue #973 acceptance contracts and SQL digest integration tests."""

from __future__ import annotations

from contextlib import contextmanager
from datetime import date, datetime, timedelta
from unittest.mock import MagicMock
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.timezones import ET
from app.models.api_audit_log import ApiAuditLog
from app.models.user import User
from app.models.user_activity import UserActivity
from app.services.activity_digest import build_daily_activity_report, mask_email, mask_ip
from app.tasks import API_QUIET_BEAT_ENTRIES, admin_tasks, celery_app
from app.tests.conftest import seed_user

ANCHOR = datetime(2026, 12, 30, 8, 0, tzinfo=ET)


@pytest.fixture
def fixed_today(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("app.services.activity_digest.today_et", lambda: date(2026, 12, 30))


def _u(db: Session, email: str, offset_min: int) -> User:
    u = seed_user(db, uuid4(), email)
    u.created_at = ANCHOR + timedelta(minutes=offset_min)
    db.flush()
    return u


def _add(
    db: Session,
    offset_min: float,
    ev: str,
    uid: UUID | None = None,
    ip: str | None = "198.51.100.1",
    **detail: object,
) -> None:
    at = ANCHOR + timedelta(minutes=offset_min)
    db.add(UserActivity(occurred_at=at, user_id=uid, event=ev, detail=detail, client_ip=ip))


def _aud(
    db: Session,
    offset_min: float,
    uid: UUID | None,
    ep: str,
    code: int = 200,
    ip: str = "203.0.113.99",
) -> None:
    at = ANCHOR + timedelta(minutes=offset_min)
    db.add(
        ApiAuditLog(
            occurred_at=at, user_id=uid, endpoint=ep, params={}, status_code=code, client_ip=ip
        )
    )


def test_internal_public_page_and_web_signup(
    app_client: TestClient, db_session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    vid = "11111111-2222-3333-4444-555555555555"
    ok = app_client.post(
        "/internal/activity/public-page",
        json={"path": "/signup", "source": "Google", "crawler": None},
        headers={"user-agent": "", "x-portfonia-visitor-id": vid},
    )
    assert ok.status_code == 204
    blocked = app_client.post(
        "/internal/activity/public-page",
        json={"path": "/"},
        headers={"x-forwarded-host": "portfonia.com"},
    )
    assert blocked.status_code == 404
    [pub] = list(
        db_session.scalars(select(UserActivity).where(UserActivity.event == "public_page"))
    )
    assert pub.detail == {"visitor_id": vid, "path": "/signup", "source": "Google", "crawler": None}
    assert pub.user_agent == ""

    monkeypatch.setattr("app.routers.auth.verify_signup_solution", lambda _: True)
    monkeypatch.setattr("app.routers.auth.create_auth_user", lambda email, pw: str(uuid4()))
    monkeypatch.setattr("app.routers.auth.enqueue_account_verification", lambda _: None)
    body = {
        "altcha": "ok",
        "email": "newweb@example.com",
        "password": "correcthorsebattery",
        "tos_accepted": True,
    }
    res = app_client.post("/auth/signup", json=body, headers={"x-portfonia-visitor-id": vid})
    assert res.status_code == 201
    assert app_client.post("/auth/signup", json=body).status_code == 400
    [ws] = list(db_session.scalars(select(UserActivity).where(UserActivity.event == "web_signup")))
    assert str(ws.user_id) == res.json()["id"]
    assert ws.detail == {"visitor_id": vid}


def test_acceptance_01_boundaries_and_schedule(
    db_session: Session, monkeypatch: pytest.MonkeyPatch, fixed_today: None
) -> None:
    assert API_QUIET_BEAT_ENTRIES["daily-activity-digest"] is False
    sch = celery_app.conf.beat_schedule["daily-activity-digest"]["schedule"]
    assert sch.hour == {8}
    assert sch.minute == {0}
    vid = "vid-boundary"
    _add(db_session, -1440, "public_page", ip="198.51.100.1", path="/pricing", visitor_id=vid)
    _add(db_session, -1439, "public_page", ip="198.51.100.1", path="/terms", visitor_id=vid)
    _add(db_session, 0, "public_page", ip="198.51.100.2", path="/pricing", visitor_id=vid)
    _add(db_session, -1440.1, "public_page", ip="198.51.100.3", path="/about", visitor_id=vid)
    db_session.commit()

    @contextmanager
    def _sf():  # type: ignore[no-untyped-def]
        yield db_session

    sent = MagicMock(return_value=True)
    monkeypatch.setattr("app.core.database.SessionLocal", _sf)
    monkeypatch.setattr(admin_tasks, "send_ops_alert", sent)
    assert admin_tasks.send_daily_activity_digest() == "sent"
    sent.assert_called_once()
    assert sent.call_args.kwargs.get("severity") == "INFO"
    body = sent.call_args.args[1]
    assert "198.51.*.1" in body
    assert "198.51.*.2" not in body
    assert "198.51.*.3" not in body


def test_acceptance_02_conversion_and_other_account_login(
    db_session: Session, fixed_today: None
) -> None:
    ip, vg, vd, vo = (
        "203.0.113.10",
        "vid-browser-google-0001",
        "vid-browser-direct-0002",
        "vid-other-acct-0003",
    )
    u_new = _u(db_session, "converter@example.com", -595)
    u_other = _u(db_session, "elsewhere@example.com", -599)
    _add(db_session, -600, "public_page", ip=ip, path="/", source="Google", visitor_id=vg)
    _add(db_session, -598, "public_page", ip=ip, path="/signup", visitor_id=vg)
    _add(db_session, -595, "web_signup", u_new.id, ip=ip, visitor_id=vg)
    _add(db_session, -594, "login", u_new.id, ip=ip, visitor_id=vg)
    _add(db_session, -599, "public_page", ip=ip, path="/pricing", visitor_id=vd)
    _add(db_session, -598, "public_page", ip=ip, path="/login", visitor_id=vo)
    _add(db_session, -597, "login", u_other.id, ip=ip, visitor_id=vo)
    db_session.commit()

    body = build_daily_activity_report(db_session)[2]
    assert "- Distinct IPs overall: 1" in body
    assert "- Overall: 1 / 2 (50%)" in body
    assert "- Google: 1 / 1 (100%)" in body
    assert "- Direct/unknown: 0 / 1 (0%)" in body
    assert vg not in body
    assert vd not in body


def test_acceptance_03_and_03a_crawlers_agent_and_holdings_change(
    db_session: Session, fixed_today: None
) -> None:
    ex = _u(db_session, "existing@example.com", -14400)
    ag = _u(db_session, "agentnew@example.com", -350)
    _add(db_session, -360, "public_page", ip="66.249.66.1", path="/", crawler="Googlebot")
    _add(db_session, -359, "public_page", ip="198.51.100.11", path="/", crawler="Other bot")
    _add(
        db_session,
        -358,
        "public_page",
        ip="198.51.100.40",
        path="/login",
        visitor_id="vid-existing-0001",
    )
    _add(db_session, -357, "login", ex.id, ip="198.51.100.40", visitor_id="vid-existing-0001")
    _add(db_session, -356, "holdings_change", ex.id, ip=None, source="web")
    _add(db_session, -350, "token", ag.id, ip="203.0.113.99", source="agent_signup")
    _aud(db_session, -350, ag.id, "/agent/v1/signup", 201)
    db_session.commit()

    body = build_daily_activity_report(db_session)[2]
    assert "- Overall: 0 / 0 (N/A)" in body
    assert "- Suspected crawler IPs: 2" in body
    assert "- New Agent accounts: 1" in body
    assert "- New Web accounts: 0" in body
    assert "- Active existing accounts: 1" in body
    assert "crawler:" not in body
    assert "IP unknown" not in body


def test_acceptance_04_and_05_splits_spans_dedup_and_masking(
    db_session: Session, fixed_today: None
) -> None:
    u1 = _u(db_session, "alexander@example.com", -7200)
    u2 = _u(db_session, "abcdef@example.com", -7200)
    for offset in (-1380, -1370, -1340):
        _add(db_session, offset, "page_view", u1.id, "23.45.67.12", path="/portfolio")
    _aud(db_session, -1380, u1.id, "/agent/v1/account", 200, "23.45.67.12")
    _aud(db_session, -1020, u1.id, "/agent/v1/holdings", 200, "23.45.67.12")
    _add(
        db_session, -1320, "page_view", u2.id, "2001:db8:85a3:0:0:8a2e:370:7334", path="/portfolio"
    )
    vid = "vid-anon-human-0001"
    _add(db_session, -1319, "public_page", ip="198.51.100.5", path="/", visitor_id=vid)
    _add(db_session, -1318, "public_page", ip="198.51.100.5", path="/terms", visitor_id=vid)
    _add(db_session, -1318, "public_page", ip="66.249.66.2", path="/", crawler="GPTBot")
    db_session.commit()

    assert mask_email("alexander@example.com") == "ale***der@example.com"
    assert mask_email("abcdef@example.com") == "abcdef@example.com"
    assert mask_ip("23.45.67.12") == "23.45.*.12"
    body = build_daily_activity_report(db_session)[2]
    assert "- Total active accounts: 2" in body
    assert "- Web active accounts: 2" in body
    assert "- Agent active accounts: 1" in body
    assert (
        "ale***der@example.com | IP 23.45.*.12 | Web | first 2026-12-29 09:00 ET | span 10m | count 2"
        in body
    )
    assert (
        "ale***der@example.com | IP 23.45.*.12 | Web | first 2026-12-29 09:40 ET | span 0m | count 1"
        in body
    )
    assert (
        "ale***der@example.com | IP 23.45.*.12 | Agent | first 2026-12-29 09:00 ET | span 6h | count 2"
        in body
    )
    assert "abcdef@example.com" in body
    assert "alexander@example.com" not in body
    assert "23.45.67.12" not in body
    assert "8a2e" not in body
    assert "- Suspected crawler IPs: 1" in body
    assert "crawler:GPTBot" not in body
    assert "anonymous | IP 198.51.*.5" in body


def _detail(body: str) -> list[str]:
    heading, *rows = body.split("\n\n")[-1].splitlines()
    assert heading == (
        "Likely Human and Agent Activity (current 24h, single-page visitors not listed):"
    )
    return rows


def test_scanner_counted_but_not_listed(db_session: Session, fixed_today: None) -> None:
    ip = "198.51.100.77"
    for i in range(10):
        _aud(db_session, -300 + i, None, f"/agent/v1/probe-{i}", 401, ip)
    _add(db_session, -280, "public_page", ip=ip, path="/", visitor_id="vid-scan-1")
    _add(db_session, -250, "public_page", ip=ip, path="/signup", visitor_id="vid-scan-2")
    db_session.commit()

    body = build_daily_activity_report(db_session)[2]
    detail = _detail(body)
    assert "- Suspected scanner IPs: 1 (prev 24h: 0, delta: +1)" in body
    assert "- Likely human Web IPs: 0 (prev 24h: 0, delta: +0)" in body
    assert "- Signed-out IPs: 0 (prev 24h: 0, delta: +0)" in body
    assert "- Signup-page IPs: 0 (prev 24h: 0, delta: +0)" in body
    assert "- Web page views: 0 (prev 24h: 0, delta: +0)" in body
    assert "- Overall: 0 / 0 (N/A) [prev 24h: 0 / 0 (N/A)]" in body
    assert "- Agent account calls: 0 (prev 24h: 0, delta: +0)" in body
    assert "- Anonymous Agent calls: 10 (prev 24h: 0, delta: +10)" in body
    assert "- Agent calls:" not in body
    assert detail == ["- none"]


def test_below_threshold_anonymous_agent_stays_listed(
    db_session: Session, fixed_today: None
) -> None:
    ip = "198.51.100.78"
    for i in range(9):
        _aud(db_session, -300 + i, None, f"/agent/v1/probe-{i}", 401, ip)
    for i in range(3):
        _aud(db_session, -290 + i, None, "/agent/v1/probe-0", 401, ip)
    _add(db_session, -280, "public_page", ip=ip, path="/", visitor_id="vid-agent-1")
    db_session.commit()

    body = build_daily_activity_report(db_session)[2]
    detail = _detail(body)
    assert "- Suspected scanner IPs: 0 (prev 24h: 0, delta: +0)" in body
    assert "- Likely human Web IPs: 1 (prev 24h: 0, delta: +1)" in body
    assert "- Anonymous Agent calls: 12 (prev 24h: 0, delta: +12)" in body
    assert detail == [
        "- anonymous | IP 198.51.*.78 | Agent | first 2026-12-30 03:00 ET | span 12m | count 12"
    ]


def test_signed_in_user_on_scanner_ip_stays_account_activity(
    db_session: Session, fixed_today: None
) -> None:
    ip = "198.51.100.79"
    u = _u(db_session, "acct@example.com", -7200)
    for i in range(10):
        _aud(db_session, -300 + i, None, f"/agent/v1/probe-{i}", 401, ip)
    _add(db_session, -250, "page_view", u.id, ip=ip, path="/portfolio")
    _aud(db_session, -245, u.id, "/agent/v1/account", 200, ip)
    db_session.commit()

    body = build_daily_activity_report(db_session)[2]
    detail = _detail(body)
    assert "- Suspected scanner IPs: 1 (prev 24h: 0, delta: +1)" in body
    assert "- Agent account calls: 1 (prev 24h: 0, delta: +1)" in body
    assert "- Anonymous Agent calls: 10 (prev 24h: 0, delta: +10)" in body
    assert detail == [
        "- acct@example.com | IP 198.51.*.79 | Web | first 2026-12-30 03:50 ET | span 0m | count 1",
        "- acct@example.com | IP 198.51.*.79 | Agent | first 2026-12-30 03:55 ET | span 0m | count 1",
    ]


def test_scanner_rule_runs_separately_per_window(db_session: Session, fixed_today: None) -> None:
    ip = "198.51.100.80"
    for i in range(10):
        _aud(db_session, -1800 + i, None, f"/agent/v1/probe-{i}", 401, ip)
    _add(db_session, -120, "public_page", ip=ip, path="/", visitor_id="vid-next-day")
    db_session.commit()

    body = build_daily_activity_report(db_session)[2]
    detail = _detail(body)
    assert "- Suspected scanner IPs: 0 (prev 24h: 1, delta: -1)" in body
    assert "- Likely human Web IPs: 1 (prev 24h: 0, delta: +1)" in body
    assert detail == ["- none"]


def test_multi_page_visitors_counted_per_window(db_session: Session, fixed_today: None) -> None:
    scan_ip = "198.51.100.81"
    for i in range(10):
        _aud(db_session, -300 + i, None, f"/agent/v1/probe-{i}", 401, scan_ip)
    for offset, vid, path, ip in (
        (-200, "vid-a", "/", "198.51.100.1"),
        (-199, "vid-a", "/pricing", "198.51.100.1"),
        (-198, "vid-b", "/", "198.51.100.2"),
        (-197, "vid-b", "/", "198.51.100.2"),
        (-196, "vid-c", "/", "198.51.100.3"),
        (-195, "vid-scan", "/", scan_ip),
        (-194, "vid-scan", "/signup", scan_ip),
        (-1700, "vid-prev", "/", "198.51.100.4"),
        (-1699, "vid-prev", "/about", "198.51.100.4"),
    ):
        _add(db_session, offset, "public_page", ip=ip, path=path, visitor_id=vid)
    db_session.commit()

    body = build_daily_activity_report(db_session)[2]
    assert "- Multi-page visitors (2+ pages): 1 (prev 24h: 1, delta: +0)" in body
    assert "- Likely human Web IPs: 3 (prev 24h: 1, delta: +2)" in body


def test_detail_lists_accounts_agents_and_multi_page_visitors_only(
    db_session: Session, fixed_today: None
) -> None:
    u = _u(db_session, "acct@example.com", -7200)
    _add(db_session, -200, "page_view", u.id, ip="198.51.100.1", path="/portfolio")
    _aud(db_session, -190, None, "/agent/v1/account", 401, "198.51.100.2")
    _add(db_session, -180, "public_page", ip="198.51.100.3", path="/", visitor_id="vid-two")
    _add(db_session, -179, "public_page", ip="198.51.100.3", path="/about", visitor_id="vid-two")
    _add(db_session, -170, "public_page", ip="198.51.100.4", path="/", visitor_id="vid-one")
    _add(db_session, -160, "public_page", ip="66.249.66.9", path="/", crawler="Googlebot")
    db_session.commit()

    body = build_daily_activity_report(db_session)[2]
    assert "- Suspected crawler IPs: 1 (prev 24h: 0, delta: +1)" in body
    assert "- Likely human Web IPs: 3 (prev 24h: 0, delta: +3)" in body
    assert "Crawlers and Scanners" not in body
    assert _detail(body) == [
        "- acct@example.com | IP 198.51.*.1 | Web | first 2026-12-30 04:40 ET | span 0m | count 1",
        "- anonymous | IP 198.51.*.2 | Agent | first 2026-12-30 04:50 ET | span 0m | count 1",
        "- anonymous | IP 198.51.*.3 | Web | first 2026-12-30 05:00 ET | span 1m | count 2",
    ]
