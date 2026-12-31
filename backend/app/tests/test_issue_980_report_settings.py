"""Acceptance tests for issue #980: agent report settings read/write and guidance."""

from __future__ import annotations

from datetime import datetime, timedelta
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.core.timezones import ET, today_et
from app.models.user import User
from app.routers.agent import (
    _SUBSCRIPTION_NO_TASK_STEP_NO_EMAIL,
    _SUBSCRIPTION_PULL_SENTENCE_NO_EMAIL,
)
from app.services.api_tokens import new_token
from app.services.report_markdown import SECTION_ORDER
from app.tests.conftest import TEST_USER_ID, seed_user


def _make_token(session: Session, user: User, *, permission: str) -> dict[str, str]:
    _, plaintext = new_token(session, user.id, f"tok-{permission}", None, permission=permission)
    session.commit()
    return {"Authorization": f"Bearer {plaintext}"}


def _seed(
    session: Session,
    *,
    jade: bool = False,
    locale: str = "en",
    base_currency: str = "USD",
    email_sections: list[str] | None = None,
    news_flash_enabled: bool = False,
    cadence: str = "none",
) -> User:
    user = seed_user(session, TEST_USER_ID)
    user.locale = locale
    user.base_currency = base_currency
    user.email_sections = list(SECTION_ORDER) if email_sections is None else list(email_sections)
    user.news_flash_enabled = news_flash_enabled
    if jade:
        user.subscription_status = "active"
        user.subscription_type = "jade"
        user.report_cadence = "daily" if cadence == "none" else cadence
        user.subscription_expires_on = today_et() + timedelta(days=30)
    else:
        user.subscription_status = "inactive"
        user.subscription_type = None
        user.report_cadence = cadence
    session.commit()
    return user


@pytest.fixture(autouse=True)
def _no_quiet_window(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("app.core.agent_limits.quiet_retry_after", lambda _: None)


def test_01_account_returns_stored_report_settings_with_empty_next_steps(
    app_client: TestClient, db_session: Session
) -> None:
    user = _seed(
        db_session,
        locale="zh-Hant",
        base_currency="HKD",
        email_sections=["macro", "holdings"],
        news_flash_enabled=True,
    )
    headers = _make_token(db_session, user, permission="read_only")
    resp = app_client.get("/agent/v1/account", headers=headers)
    assert resp.status_code == 200, resp.text
    assert resp.json()["report_settings"] == {
        "report_language": "zh-Hant",
        "report_currency": "HKD",
        "email_sections": ["macro", "holdings"],
        "news_flash_enabled": True,
        "next_steps": [],
    }


def test_02_empty_email_sections_adds_one_report_settings_next_step(
    app_client: TestClient, db_session: Session
) -> None:
    user = _seed(db_session, email_sections=[])
    headers = _make_token(db_session, user, permission="read_only")
    resp = app_client.get("/agent/v1/account", headers=headers)
    assert resp.status_code == 200, resp.text
    settings = resp.json()["report_settings"]
    assert settings["email_sections"] == []
    assert len(settings["next_steps"]) == 1


def test_03_jade_patch_all_five_fields_stores_audits_and_guides(
    app_client: TestClient, db_session: Session
) -> None:
    user = _seed(
        db_session,
        jade=True,
        locale="en",
        base_currency="USD",
        email_sections=list(SECTION_ORDER),
        news_flash_enabled=False,
        cadence="daily",
    )
    headers = _make_token(db_session, user, permission="holdings_write")
    resp = app_client.patch(
        "/agent/v1/settings",
        json={
            "report_language": "zh",
            "report_currency": "EUR",
            "email_sections": ["macro", "calendar"],
            "news_flash_enabled": True,
            "cadence": "weekly",
        },
        headers=headers,
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["subscription"]["cadence"] == "weekly"
    assert body["report_settings"] == {
        "report_language": "zh",
        "report_currency": "EUR",
        "email_sections": ["macro", "calendar"],
        "news_flash_enabled": True,
        "next_steps": [],
    }
    assert len(body["next_steps"]) == 2

    db_session.expire_all()
    refreshed = db_session.get(User, TEST_USER_ID)
    assert refreshed is not None
    assert refreshed.locale == "zh"
    assert refreshed.base_currency == "EUR"
    assert refreshed.email_sections == ["macro", "calendar"]
    assert refreshed.news_flash_enabled is True
    assert refreshed.report_cadence == "weekly"

    currency_rows = (
        db_session.execute(
            text(
                "SELECT old_currency, new_currency, source, actor_user_id "
                "FROM report_currency_changes WHERE user_id = :uid"
            ),
            {"uid": TEST_USER_ID},
        )
        .mappings()
        .all()
    )
    assert len(currency_rows) == 1
    assert currency_rows[0]["old_currency"] == "USD"
    assert currency_rows[0]["new_currency"] == "EUR"
    assert currency_rows[0]["source"] == "self"
    assert currency_rows[0]["actor_user_id"] == TEST_USER_ID

    activity_rows = (
        db_session.execute(
            text("SELECT event, detail FROM user_activity WHERE user_id = :uid ORDER BY id"),
            {"uid": TEST_USER_ID},
        )
        .mappings()
        .all()
    )
    assert len(activity_rows) == 5
    assert all(row["detail"].get("source") == "agent" for row in activity_rows)
    events_and_keys = [
        (row["event"], row["detail"].get("action") or row["detail"].get("setting"))
        for row in activity_rows
    ]
    assert set(events_and_keys) == {
        ("subscription", "cadence"),
        ("settings", "report_language"),
        ("settings", "report_currency"),
        ("settings", "email_sections"),
        ("settings", "news_flash_enabled"),
    }


def test_04_email_sections_out_of_order_normalized_to_section_order(
    app_client: TestClient, db_session: Session
) -> None:
    user = _seed(db_session)
    headers = _make_token(db_session, user, permission="holdings_write")
    resp = app_client.patch(
        "/agent/v1/settings",
        json={"email_sections": ["exposure", "key_changes", "macro"]},
        headers=headers,
    )
    assert resp.status_code == 200, resp.text
    expected = [key for key in SECTION_ORDER if key in {"exposure", "key_changes", "macro"}]
    assert resp.json()["report_settings"]["email_sections"] == expected
    db_session.expire_all()
    refreshed = db_session.get(User, TEST_USER_ID)
    assert refreshed is not None
    assert refreshed.email_sections == expected


@pytest.mark.parametrize(
    "payload",
    [
        {"report_language": "zh", "news_flash_enabled": True},
        {"report_language": "zh", "cadence": "weekly"},
    ],
)
def test_05_non_jade_cannot_enable_news_flash_or_change_cadence_and_language_unchanged(
    app_client: TestClient, db_session: Session, payload: dict[str, object]
) -> None:
    user = _seed(db_session, jade=False, locale="en")
    headers = _make_token(db_session, user, permission="holdings_write")
    resp = app_client.patch("/agent/v1/settings", json=payload, headers=headers)
    assert resp.status_code == 403, resp.text
    assert resp.json()["detail"]["code"] == "subscription_required"
    db_session.expire_all()
    refreshed = db_session.get(User, TEST_USER_ID)
    assert refreshed is not None
    assert refreshed.locale == "en"


def test_06_non_jade_can_turn_news_flash_off(app_client: TestClient, db_session: Session) -> None:
    user = _seed(db_session, jade=False, news_flash_enabled=True)
    headers = _make_token(db_session, user, permission="holdings_write")
    resp = app_client.patch(
        "/agent/v1/settings", json={"news_flash_enabled": False}, headers=headers
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["report_settings"]["news_flash_enabled"] is False
    db_session.expire_all()
    refreshed = db_session.get(User, TEST_USER_ID)
    assert refreshed is not None
    assert refreshed.news_flash_enabled is False


def test_07_read_only_token_gets_403_holdings_write_required(
    app_client: TestClient, db_session: Session
) -> None:
    user = _seed(db_session, jade=True, locale="en")
    headers = _make_token(db_session, user, permission="read_only")
    resp = app_client.patch("/agent/v1/settings", json={"report_language": "zh"}, headers=headers)
    assert resp.status_code == 403, resp.text
    assert resp.json()["detail"]["code"] == "holdings_write_required"
    db_session.expire_all()
    refreshed = db_session.get(User, TEST_USER_ID)
    assert refreshed is not None
    assert refreshed.locale == "en"


@pytest.mark.parametrize(
    "payload",
    [
        {},
        {"unknown_field": True},
        {"report_currency": "ZZZ"},
    ],
)
def test_08_invalid_bodies_return_422(
    app_client: TestClient, db_session: Session, payload: dict[str, object]
) -> None:
    user = _seed(db_session, jade=True)
    headers = _make_token(db_session, user, permission="holdings_write")
    resp = app_client.patch("/agent/v1/settings", json=payload, headers=headers)
    assert resp.status_code == 422, resp.text


def test_09_subscription_next_steps_omit_email_when_sections_empty(
    app_client: TestClient, db_session: Session
) -> None:
    user = _seed(db_session, email_sections=[])
    user.email_verified_at = datetime.now(tz=ET)
    user.credit_gift_balance = Decimal("60.00")
    db_session.commit()
    headers = _make_token(db_session, user, permission="holdings_write")
    resp = app_client.post("/agent/v1/subscription", json={"type": "weekly"}, headers=headers)
    assert resp.status_code == 200, resp.text
    next_steps = resp.json()["next_steps"]
    assert len(next_steps) == 3
    assert _SUBSCRIPTION_PULL_SENTENCE_NO_EMAIL in next_steps[1]
    assert next_steps[2] == _SUBSCRIPTION_NO_TASK_STEP_NO_EMAIL
