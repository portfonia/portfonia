"""Issue #967: per-user briefing email section selection, migration, API, and sending."""

from __future__ import annotations

import logging
import re
import uuid
from datetime import UTC, date, datetime
from unittest.mock import MagicMock, patch

import pytest
from alembic.config import Config
from alembic.script import ScriptDirectory
from bs4 import BeautifulSoup
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, inspect, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from alembic import command
from app.core.config import get_settings
from app.models.report import Report
from app.models.user import User
from app.models.user_activity import UserActivity
from app.services import email_sender
from app.tests.conftest import TEST_USER_ID
from app.tests.test_me_router import _seed_user

ALL_SECTIONS = ["key_changes", "portfolio", "macro", "calendar", "holdings", "exposure"]

SAMPLE_REPORT_MD = """# Portfonia Holdings Briefing — 2026-12-27 17:00 ET

Data window: 2026-12-24 to 2026-12-27

## §1 Portfolio Snapshot

Portfolio content here.

## §2 Macro Events

Macro content here.

## §2.5 Forward Calendar

Calendar content here.

## §3 Holdings Context

Holdings content here.

## §4 Exposure & Price Data

Exposure content here.
---
### Notes & Disclaimer

For informational purposes only.
"""

SAMPLE_REPORT_NO_CALENDAR_MD = """# Portfonia Holdings Briefing — 2026-12-27 17:00 ET

Data window: 2026-12-24 to 2026-12-27

## §1 Portfolio Snapshot

Portfolio content here.

## §2 Macro Events

Macro content here.

## §3 Holdings Context

Holdings content here.

## §4 Exposure & Price Data

Exposure content here.

---
### Notes & Disclaimer

For informational purposes only.
"""


def _mock_resend_client() -> MagicMock:
    mock_resp = MagicMock()
    mock_resp.raise_for_status.return_value = None
    mock_resp.json.return_value = {"id": "re_test_967"}
    mock_client = MagicMock()
    mock_client.__enter__.return_value.post.return_value = mock_resp
    return mock_client


def _mock_settings(frontend_url: str = "https://portfonia.com") -> MagicMock:
    s = MagicMock()
    s.RESEND_API_KEY.get_secret_value.return_value = "re_test_key"
    s.EMAIL_FROM = "Portfonia <portfonia@physicalclue.us>"
    s.EMAIL_REPLY_TO = "portfonia@physicalclue.us"
    s.OUTPUT_LANG = "en"
    s.FRONTEND_URL = frontend_url
    return s


def _seed_verified_user(
    db_session: Session,
    *,
    user_id: uuid.UUID,
    email: str,
    locale: str = "en",
    email_sections: list[str] | None = None,
) -> User:
    user = User(
        id=user_id,
        auth_provider="supabase",
        auth_subject=f"sub-{user_id}",
        email=email,
        status="active",
        locale=locale,
        base_currency="USD",
        report_cadence="daily",
        subscription_status="active",
        subscription_type="daily",
        email_verified_at=datetime(2026, 12, 1, tzinfo=UTC),
    )
    if email_sections is not None:
        user.email_sections = email_sections
    db_session.add(user)
    db_session.flush()
    return user


def _seed_report(db_session: Session, user_id: uuid.UUID, report_md: str) -> Report:
    report = Report(
        id=uuid.uuid4(),
        user_id=user_id,
        report_date=date(2026, 12, 27),
        report_type="incremental",
        session_node="daily_close",
        status="success",
        report_md=report_md,
    )
    db_session.add(report)
    db_session.flush()
    return report


def test_migration_email_sections_default_check_and_downgrade(alembic_cfg: Config) -> None:
    script = ScriptDirectory.from_config(alembic_cfg)
    assert script.get_heads() == ["k97900000001"]

    command.upgrade(alembic_cfg, "k96000000001")
    engine = create_engine(get_settings().database_url)
    user_id = uuid.uuid4()
    try:
        assert "email_sections" not in {c["name"] for c in inspect(engine).get_columns("users")}
        with engine.begin() as conn:
            conn.execute(
                text(
                    """
                    INSERT INTO users (
                        id, auth_provider, auth_subject, email, status,
                        locale, base_currency, report_cadence
                    ) VALUES (
                        :id, 'supabase', :sub, :email, 'active',
                        'en', 'USD', 'none'
                    )
                    """
                ),
                {"id": user_id, "sub": f"mig-{user_id}", "email": f"mig-{user_id}@example.com"},
            )

        command.upgrade(alembic_cfg, "head")
        with engine.connect() as conn:
            val = conn.execute(
                text("SELECT email_sections FROM users WHERE id = :id"),
                {"id": user_id},
            ).scalar_one()
            assert val == ALL_SECTIONS

        with pytest.raises(IntegrityError), engine.begin() as conn:
            conn.execute(
                text("UPDATE users SET email_sections = ARRAY['unknown']::text[] WHERE id = :id"),
                {"id": user_id},
            )

        command.downgrade(alembic_cfg, "k96000000001")
        assert "email_sections" not in {c["name"] for c in inspect(engine).get_columns("users")}
    finally:
        command.upgrade(alembic_cfg, "head")
        with engine.begin() as conn:
            conn.execute(text("DELETE FROM users WHERE id = :id"), {"id": user_id})
        engine.dispose()


def test_patch_email_sections_order_dedup_empty_invalid_isolation_and_activity(
    app_client: TestClient, db_session: Session
) -> None:
    _seed_user(db_session)
    other_id = uuid.uuid4()
    _seed_verified_user(db_session, user_id=other_id, email=f"other-{other_id}@example.com")

    resp = app_client.patch(
        "/me/email-sections", json={"email_sections": ["exposure", "macro", "exposure"]}
    )
    assert resp.status_code == 200
    assert resp.json() == {"email_sections": ["macro", "exposure"]}

    db_session.expire_all()
    me_row = db_session.get(User, TEST_USER_ID)
    other_row = db_session.get(User, other_id)
    assert me_row is not None and me_row.email_sections == ["macro", "exposure"]
    assert other_row is not None and other_row.email_sections == ALL_SECTIONS

    activities = (
        db_session.execute(
            select(UserActivity)
            .where(UserActivity.user_id == TEST_USER_ID, UserActivity.event == "settings")
            .order_by(UserActivity.id.asc())
        )
        .scalars()
        .all()
    )
    assert any(
        a.detail == {"setting": "email_sections", "value": ["macro", "exposure"]}
        for a in activities
    )

    resp_empty = app_client.patch("/me/email-sections", json={"email_sections": []})
    assert resp_empty.status_code == 200
    assert resp_empty.json() == {"email_sections": []}

    resp_bad = app_client.patch("/me/email-sections", json={"email_sections": ["macro", "bogus"]})
    assert resp_bad.status_code == 422


def test_get_me_returns_email_sections(app_client: TestClient, db_session: Session) -> None:
    _seed_user(db_session)
    resp = app_client.get("/me")
    assert resp.status_code == 200
    assert resp.json()["email_sections"] == ALL_SECTIONS

    app_client.patch("/me/email-sections", json={"email_sections": ["portfolio", "holdings"]})
    resp2 = app_client.get("/me")
    assert resp2.status_code == 200
    assert resp2.json()["email_sections"] == ["portfolio", "holdings"]


@patch("app.services.email_sender.get_settings")
@patch("app.services.email_sender.httpx.Client")
def test_send_report_email_all_five_unchanged(
    mock_client_cls: MagicMock, mock_settings: MagicMock, db_session: Session
) -> None:
    mock_settings.return_value = _mock_settings()
    mock_client = _mock_resend_client()
    mock_client_cls.return_value = mock_client

    uid = uuid.uuid4()
    _seed_verified_user(
        db_session, user_id=uid, email=f"all5-{uid}@example.com", email_sections=list(ALL_SECTIONS)
    )
    report = _seed_report(db_session, uid, SAMPLE_REPORT_MD)

    ok = email_sender.send_report_email(report, db_session)
    assert ok is True

    payload = mock_client.__enter__.return_value.post.call_args.kwargs["json"]
    text_body: str = payload["text"]
    unsub_url = payload["headers"]["List-Unsubscribe"].strip("<>")
    expected_text = (
        SAMPLE_REPORT_MD
        + "\n\n"
        + email_sender._UNSUBSCRIBE_FOOTER_COPY["en"]["text"].format(url=unsub_url)
    )
    assert text_body == expected_text
    assert f"https://portfonia.com/reports/{report.id}" not in text_body
    assert f"https://portfonia.com/reports/{report.id}" not in payload["html"]


@patch("app.services.email_sender.get_settings")
@patch("app.services.email_sender.httpx.Client")
def test_send_report_email_subset_macro_and_exposure(
    mock_client_cls: MagicMock, mock_settings: MagicMock, db_session: Session
) -> None:
    mock_settings.return_value = _mock_settings()
    mock_client = _mock_resend_client()
    mock_client_cls.return_value = mock_client

    uid = uuid.uuid4()
    _seed_verified_user(
        db_session,
        user_id=uid,
        email=f"sub-{uid}@example.com",
        email_sections=["macro", "exposure"],
    )
    report = _seed_report(db_session, uid, SAMPLE_REPORT_MD)

    ok = email_sender.send_report_email(report, db_session)
    assert ok is True

    payload = mock_client.__enter__.return_value.post.call_args.kwargs["json"]
    text_body: str = payload["text"]
    html_body: str = payload["html"]
    full_url = f"https://portfonia.com/reports/{report.id}"
    unsub_url = payload["headers"]["List-Unsubscribe"].strip("<>")

    for body in (text_body, html_body):
        assert "Portfonia Holdings Briefing" in body
        assert "Macro content here." in body
        assert "Exposure content here." in body
        assert full_url in body
        assert "For informational purposes only." in body
        assert unsub_url in body
        assert "Portfolio content here." not in body
        assert "Calendar content here." not in body
        assert "Holdings content here." not in body

    soup = BeautifulSoup(html_body, "html.parser")
    assert soup.find("hr") is not None
    full_link = soup.find("a", href=full_url)
    unsub_link = soup.find("a", href=unsub_url)
    assert full_link is not None
    assert unsub_link is not None
    assert full_link.find_parent(["h1", "h2", "h3", "h4", "h5", "h6"]) is None
    assert report.report_md == SAMPLE_REPORT_MD


@patch("app.services.email_sender.get_settings")
@patch("app.services.email_sender.httpx.Client")
def test_send_report_email_no_content_in_selected_sections(
    mock_client_cls: MagicMock, mock_settings: MagicMock, db_session: Session
) -> None:
    mock_settings.return_value = _mock_settings()
    mock_client = _mock_resend_client()
    mock_client_cls.return_value = mock_client

    uid = uuid.uuid4()
    _seed_verified_user(
        db_session,
        user_id=uid,
        email=f"cal-{uid}@example.com",
        email_sections=["calendar"],
    )
    report = _seed_report(db_session, uid, SAMPLE_REPORT_NO_CALENDAR_MD)

    ok = email_sender.send_report_email(report, db_session)
    assert ok is True

    payload = mock_client.__enter__.return_value.post.call_args.kwargs["json"]
    no_content = email_sender._EMAIL_SECTION_COPY["en"]["no_content"]
    assert no_content in payload["text"]
    assert no_content in payload["html"]
    assert f"https://portfonia.com/reports/{report.id}" in payload["text"]


@pytest.mark.parametrize("locale", ["zh", "zh-Hant"])
@patch("app.services.email_sender.get_settings")
@patch("app.services.email_sender.httpx.Client")
def test_send_report_email_localized_zh_and_zh_hant(
    mock_client_cls: MagicMock,
    mock_settings: MagicMock,
    db_session: Session,
    locale: str,
) -> None:
    mock_settings.return_value = _mock_settings()
    mock_client = _mock_resend_client()
    mock_client_cls.return_value = mock_client

    uid = uuid.uuid4()
    _seed_verified_user(
        db_session,
        user_id=uid,
        email=f"loc-{locale}-{uid}@example.com",
        locale=locale,
        email_sections=["calendar"],
    )
    report = _seed_report(db_session, uid, SAMPLE_REPORT_NO_CALENDAR_MD)

    ok = email_sender.send_report_email(report, db_session)
    assert ok is True

    payload = mock_client.__enter__.return_value.post.call_args.kwargs["json"]
    copy = email_sender._EMAIL_SECTION_COPY[locale]
    full_url = f"https://portfonia.com/reports/{report.id}"
    assert copy["no_content"] in payload["text"]
    assert copy["no_content"] in payload["html"]
    assert copy["full_report_text"].format(url=full_url) in payload["text"]

    soup = BeautifulSoup(payload["html"], "html.parser")
    full_link = soup.find("a", href=full_url)
    assert full_link is not None
    para = full_link.find_parent("p")
    assert para is not None
    expected_visible = re.sub(r"\[([^\]]+)\]\(\{url\}\)", r"\1", copy["full_report_html_md"])
    assert para.get_text() == expected_visible


@patch("app.services.email_sender.send_ops_alert")
@patch("app.services.email_sender.get_settings")
@patch("app.services.email_sender.httpx.Client")
def test_send_report_email_empty_sections_skips(
    mock_client_cls: MagicMock,
    mock_settings: MagicMock,
    mock_ops_alert: MagicMock,
    db_session: Session,
    caplog: pytest.LogCaptureFixture,
) -> None:
    mock_settings.return_value = _mock_settings()
    uid = uuid.uuid4()
    _seed_verified_user(
        db_session,
        user_id=uid,
        email=f"empty-{uid}@example.com",
        email_sections=[],
    )
    report = _seed_report(db_session, uid, SAMPLE_REPORT_MD)

    email_sender.logger.disabled = False
    with caplog.at_level(logging.INFO, logger=email_sender.logger.name):
        ok = email_sender.send_report_email(report, db_session)

    assert ok is True
    mock_client_cls.assert_not_called()
    mock_ops_alert.assert_not_called()
    assert report.email_sent_at is None
    assert report.provider_message_id is None
    assert report.report_html is None
    assert report.recipient_email is None
    assert report.recipient_purpose is None
    assert any(
        "email_skip_reason=no_sections_selected" in rec.getMessage() and rec.levelno == logging.INFO
        for rec in caplog.records
    )


def test_admin_send_report_returns_409_when_email_sections_empty(
    app_client: TestClient, db_session: Session
) -> None:
    uid = uuid.uuid4()
    _seed_verified_user(
        db_session,
        user_id=uid,
        email=f"admin409-{uid}@example.com",
        email_sections=[],
    )
    report = _seed_report(db_session, uid, SAMPLE_REPORT_MD)

    token = get_settings().ADMIN_API_TOKEN.get_secret_value()
    with patch("app.routers.admin.send_report_email") as mock_send:
        resp = app_client.post(
            f"/admin/users/{uid}/reports/{report.id}/send",
            headers={"Authorization": f"Bearer {token}"},
        )
    assert resp.status_code == 409
    assert resp.json()["detail"] == "User has turned off all email sections"
    mock_send.assert_not_called()
