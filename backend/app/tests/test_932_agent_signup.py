"""Acceptance tests for issue #932 PR A (backend)."""

from __future__ import annotations

import uuid
from datetime import datetime, time, timedelta
from decimal import Decimal
from typing import cast
from unittest.mock import MagicMock

import pytest
from altcha import v1 as altcha_v1
from altcha.v1 import AlgoType
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.timezones import ET, today_et
from app.models.api_audit_log import ApiAuditLog
from app.models.api_token import ApiToken
from app.models.credit_ledger import CreditLedgerEntry
from app.models.holding import Holding
from app.models.intel import IntelSlotRun, NewsInstrument
from app.models.news import News
from app.models.paid_intel import IntelArticle, IntelArticleLink
from app.models.upload_job import UploadJob
from app.models.user import User
from app.models.user_activity import UserActivity
from app.services.auth_provider import AuthProviderError
from app.services.credit_ledger import grant_signup_credits
from app.services.email_verification import create_verification, get_verification_status
from app.tests.conftest import TEST_USER_ID, seed_user


def _solved_email_altcha(app_client: TestClient) -> str:
    challenge_resp = app_client.get("/email-verifications/altcha-challenge")
    assert challenge_resp.status_code == 200
    challenge = challenge_resp.json()
    algorithm = cast(AlgoType, challenge["algorithm"])
    solution = altcha_v1.solve_challenge(
        challenge=challenge["challenge"],
        salt=challenge["salt"],
        algorithm=algorithm,
        max_number=challenge["maxNumber"],
    )
    assert solution is not None
    return altcha_v1.Payload(
        algorithm=algorithm,
        challenge=challenge["challenge"],
        number=solution.number,
        salt=challenge["salt"],
        signature=challenge["signature"],
    ).to_base64()


def _agent_token(
    app_client: TestClient, db_session: Session, *, permission: str = "holdings_write"
) -> dict[str, str]:
    resp = app_client.post("/me/api-tokens", json={"name": "agent", "permission": permission})
    assert resp.status_code == 201
    return {"Authorization": "Bearer " + resp.json()["token"]}


@pytest.mark.parametrize("credits", ["5.00", "0"])
def test_943_agent_signup_next_steps_mention_home_screen(
    credits: str, app_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("app.routers.auth.create_auth_user", MagicMock(return_value="auth-943"))
    monkeypatch.setattr(
        "app.tasks.email_verification_tasks.send_account_email_verification_task.delay",
        MagicMock(),
    )
    monkeypatch.setattr(
        "app.routers.agent_signup.get_settings",
        lambda: MagicMock(SIGNUP_GRANT_CREDITS=Decimal(credits)),
    )

    resp = app_client.post(
        "/agent/v1/signup", json={"email": "phone@example.com", "terms_accepted": True}
    )

    assert resp.status_code == 201, resp.text
    steps = resp.json()["next_steps"]
    assert len(steps) == 6
    assert "home screen" in steps[2]
    assert ("complimentary credits" in steps[2]) is (credits != "0")


# Item 1: agent signup returns 201 with a token that can create a holding;
# password_set false, tos_accepted_at set, zero credits, verification task enqueued.
def test_932_a1_agent_signup_creates_account_and_token(
    app_client: TestClient, db_session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    create_auth = MagicMock(return_value="agent-auth-sub-1")
    delay = MagicMock()
    monkeypatch.setattr("app.routers.auth.create_auth_user", create_auth)
    monkeypatch.setattr(
        "app.tasks.email_verification_tasks.send_account_email_verification_task.delay", delay
    )
    monkeypatch.setattr("app.core.agent_limits.quiet_retry_after", lambda _: None)

    unrelated_user = seed_user(db_session, uuid.uuid4(), "other@example.com")
    from app.services.api_tokens import new_token as create_api_token

    _other_token, other_plaintext = create_api_token(
        db_session, unrelated_user.id, "other", None, permission="read_only"
    )
    db_session.commit()

    resp = app_client.post(
        "/agent/v1/signup",
        headers={"Authorization": f"Bearer {other_plaintext}"},
        json={"email": "  AgentUser@Example.COM ", "terms_accepted": True, "locale": "en"},
    )
    assert resp.status_code == 201, resp.text
    assert resp.headers["cache-control"] == "no-store"
    body = resp.json()
    assert body["email"] == "agentuser@example.com"
    assert body["permission"] == "holdings_write"
    assert body["token"].startswith("pfa_")
    assert body["web_pages"] == {
        "portfolio": "https://portfonia.com/portfolio",
        "performance": "https://portfonia.com/portfolio/performance",
        "account": "https://portfonia.com/profile",
    }
    assert len(body["next_steps"]) == 6
    assert "https://portfonia.com/questionnaire" in body["next_steps"][2]

    user = db_session.scalar(select(User).where(User.email == "agentuser@example.com"))
    assert user is not None
    assert user.password_set is False
    assert user.tos_accepted_at is not None
    assert user.credit_gift_balance == Decimal("0.00")
    assert user.credit_cash_balance == Decimal("0.00")
    assert (
        db_session.scalar(
            select(CreditLedgerEntry).where(
                CreditLedgerEntry.user_id == user.id, CreditLedgerEntry.reason == "signup_grant"
            )
        )
        is None
    )
    delay.assert_called_once_with(str(user.id))

    activity = db_session.scalar(
        select(UserActivity).where(UserActivity.user_id == user.id, UserActivity.event == "token")
    )
    assert activity is not None
    assert activity.detail == {
        "action": "create",
        "permission": "holdings_write",
        "source": "agent_signup",
    }

    audit = db_session.scalar(
        select(ApiAuditLog)
        .where(ApiAuditLog.endpoint == "/agent/v1/signup")
        .order_by(ApiAuditLog.id.desc())
    )
    assert audit is not None
    assert audit.user_id == user.id
    assert audit.token_id is not None

    holding_resp = app_client.post(
        "/agent/v1/holdings",
        headers={
            "Authorization": f"Bearer {body['token']}",
            "Idempotency-Key": "signup-holding-1",
        },
        json={
            "version": "0",
            "holding": {
                "name": "Apple",
                "currency": "USD",
                "pricing_mode": "auto",
                "ticker": "AAPL",
                "shares": "10",
                "asset_type": "stock",
            },
        },
    )
    assert holding_resp.status_code == 201, holding_resp.text


# Item 2: email in use returns 409 email_unavailable and creates no token;
# terms_accepted false or absent returns 422.
def test_932_a2_agent_signup_taken_email_and_terms(
    app_client: TestClient, db_session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    seed_user(db_session, uuid.uuid4(), "taken@example.com")
    create_auth = MagicMock(return_value="should-not-run")
    monkeypatch.setattr("app.routers.auth.create_auth_user", create_auth)

    resp = app_client.post(
        "/agent/v1/signup",
        json={"email": "TAKEN@example.com", "terms_accepted": True},
    )
    assert resp.status_code == 409, resp.text
    detail = resp.json()["detail"]
    assert detail["code"] == "email_unavailable"
    assert "https://portfonia.com/forgot-password" in detail["message"]
    assert db_session.scalars(select(ApiToken)).all() == []
    create_auth.assert_not_called()

    assert (
        app_client.post(
            "/agent/v1/signup", json={"email": "new@example.com", "terms_accepted": False}
        ).status_code
        == 422
    )
    assert app_client.post("/agent/v1/signup", json={"email": "new@example.com"}).status_code == 422
    assert (
        app_client.post(
            "/agent/v1/signup",
            json={"email": "new@example.com", "terms_accepted": True, "extra": 1},
        ).status_code
        == 422
    )


# Item 3: DB failure after Auth user creation deletes that Auth user and leaves no token.
def test_932_a3_agent_signup_db_failure_compensates_auth_user(
    app_client: TestClient, db_session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    create_auth = MagicMock(return_value="agent-auth-sub-fail")
    delete_auth = MagicMock(return_value=True)
    monkeypatch.setattr("app.routers.auth.create_auth_user", create_auth)
    monkeypatch.setattr("app.routers.auth.delete_auth_user", delete_auth)
    monkeypatch.setattr(
        "app.routers.agent_signup.user_activity.record",
        MagicMock(side_effect=RuntimeError("boom")),
    )

    with pytest.raises(RuntimeError, match="boom"):
        app_client.post(
            "/agent/v1/signup",
            json={"email": "fail@example.com", "terms_accepted": True},
        )
    delete_auth.assert_called_once_with("agent-auth-sub-fail")
    assert db_session.scalar(select(User).where(User.email == "fail@example.com")) is None
    assert db_session.scalars(select(ApiToken)).all() == []


# Item 4: Web signup posts no credits; confirming account email posts 5.00 once;
# existing grant row gets nothing more; delivery email confirmation posts nothing.
def test_932_a4_credits_posted_at_account_email_verification(
    app_client: TestClient, db_session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("app.routers.auth.create_auth_user", MagicMock(return_value="web-sub-1"))
    monkeypatch.setattr("app.routers.auth.verify_signup_solution", lambda _: True)
    monkeypatch.setattr(
        "app.tasks.email_verification_tasks.send_account_email_verification_task.delay",
        MagicMock(),
    )
    signup_resp = app_client.post(
        "/auth/signup",
        json={
            "email": "webcred@example.com",
            "password": "long-password",
            "tos_accepted": True,
            "altcha": "ok",
        },
    )
    assert signup_resp.status_code == 201
    user = db_session.get(User, uuid.UUID(signup_resp.json()["id"]))
    assert user is not None
    assert user.credit_gift_balance == Decimal("0.00")

    # Confirm delivery email -> posts nothing
    user.delivery_email = "deliver@example.com"
    db_session.commit()
    sender = MagicMock(return_value="msg-1")
    monkeypatch.setattr("app.services.email_verification.send_verification_email", sender)
    create_verification(
        db_session, email="deliver@example.com", purpose="delivery_email", user_id=user.id
    )
    delivery_token = sender.call_args.args[1]
    resp = app_client.post(
        "/email-verifications/confirm",
        json={"token": delivery_token, "altcha": _solved_email_altcha(app_client)},
    )
    assert resp.status_code == 200
    db_session.refresh(user)
    assert user.credit_gift_balance == Decimal("0.00")

    # Confirm account email -> posts 5.00 once
    sender2 = MagicMock(return_value="msg-2")
    monkeypatch.setattr("app.services.email_verification.send_verification_email", sender2)
    create_verification(db_session, email=user.email, purpose="account_email", user_id=user.id)
    acct_token = sender2.call_args.args[1]
    resp2 = app_client.post(
        "/email-verifications/confirm",
        json={"token": acct_token, "altcha": _solved_email_altcha(app_client)},
    )
    assert resp2.status_code == 200
    db_session.refresh(user)
    assert user.credit_gift_balance == Decimal("5.00")

    # Existing grant row gets nothing more on another account_email confirm
    existing_user = seed_user(db_session, uuid.uuid4(), "already@example.com")
    grant_signup_credits(db_session, existing_user)
    db_session.commit()
    assert existing_user.credit_gift_balance == Decimal("5.00")
    sender3 = MagicMock(return_value="msg-3")
    monkeypatch.setattr("app.services.email_verification.send_verification_email", sender3)
    create_verification(
        db_session, email=existing_user.email, purpose="account_email", user_id=existing_user.id
    )
    existing_token = sender3.call_args.args[1]
    resp3 = app_client.post(
        "/email-verifications/confirm",
        json={"token": existing_token, "altcha": _solved_email_altcha(app_client)},
    )
    assert resp3.status_code == 200
    db_session.refresh(existing_user)
    assert existing_user.credit_gift_balance == Decimal("5.00")


# Item 5: Confirm with needs_password: missing password 400 password_required;
# Auth failure 503 with record still pending; success sets password, password_set, email_verified_at.
def test_932_a5_confirm_sets_first_password(
    app_client: TestClient, db_session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    user = seed_user(db_session, uuid.uuid4(), "firstpw@example.com")
    user.password_set = False
    db_session.commit()
    sender = MagicMock(return_value="msg-pw")
    monkeypatch.setattr("app.services.email_verification.send_verification_email", sender)
    create_verification(db_session, email=user.email, purpose="account_email", user_id=user.id)
    token = sender.call_args.args[1]

    status_resp = app_client.get("/email-verifications/status", params={"token": token})
    assert status_resp.status_code == 200
    assert status_resp.json()["needs_password"] is True

    # Missing password -> 400 password_required
    missing_resp = app_client.post(
        "/email-verifications/confirm",
        json={"token": token, "altcha": _solved_email_altcha(app_client)},
    )
    assert missing_resp.status_code == 400
    assert missing_resp.json()["detail"] == "password_required"

    # Auth failure -> 503, record still pending
    fail_auth = MagicMock(side_effect=AuthProviderError("down"))
    monkeypatch.setattr("app.services.email_verification.set_auth_password", fail_auth)
    fail_resp = app_client.post(
        "/email-verifications/confirm",
        json={
            "token": token,
            "altcha": _solved_email_altcha(app_client),
            "password": "new-password-123",
        },
    )
    assert fail_resp.status_code == 503
    assert get_verification_status(db_session, token=token).status == "pending"
    db_session.refresh(user)
    assert user.password_set is False
    assert user.email_verified_at is None

    # Success
    ok_auth = MagicMock()
    monkeypatch.setattr("app.services.email_verification.set_auth_password", ok_auth)
    ok_resp = app_client.post(
        "/email-verifications/confirm",
        json={
            "token": token,
            "altcha": _solved_email_altcha(app_client),
            "password": "new-password-123",
        },
    )
    assert ok_resp.status_code == 200
    ok_auth.assert_called_once_with(user.auth_subject, "new-password-123")
    db_session.refresh(user)
    assert user.password_set is True
    assert user.email_verified_at is not None
    assert user.credit_gift_balance == Decimal("5.00")


# Item 6: Without a subscription: snapshots 200; intel 200 with empty holdings,
# no summary and no article; with no report, themes come from pool and source fields are null.
def test_932_a6_unsubscribed_snapshots_and_intel(
    app_client: TestClient, db_session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    user = seed_user(db_session, TEST_USER_ID)
    user.subscription_status = "inactive"
    user.subscription_type = None
    day = today_et() - timedelta(days=1)
    published_at = datetime.combine(day, time(12, 0), tzinfo=ET)
    headline_title = "Fed holds interest rates steady amid inflation concerns"
    db_session.add(
        News(
            url_hash=f"hash-{uuid.uuid4()}",
            origin="pool",
            published_at=published_at,
            created_at=published_at,
            record={
                "title": headline_title,
                "summary": "Detailed summary that must not leak.",
                "url": "https://example.com/fed",
                "source": "wire",
            },
        )
    )
    db_session.add(
        Holding(
            user_id=TEST_USER_ID,
            name="Apple",
            ticker="AAPL",
            currency="USD",
            pricing_mode="auto",
            shares=Decimal("10"),
            market="US",
            position=0,
        )
    )
    instrument_title = "Apple announces quarterly earnings date"
    instrument_news = News(
        url_hash=f"inst-{uuid.uuid4()}",
        origin="instrument",
        published_at=published_at,
        created_at=published_at,
        record={
            "title": instrument_title,
            "summary": "Instrument summary that must not leak.",
            "url": "https://example.com/aapl",
            "source": "wire",
        },
    )
    db_session.add(instrument_news)
    db_session.flush()
    db_session.add(NewsInstrument(news_id=instrument_news.id, identifier="AAPL"))
    slot_run = IntelSlotRun(
        slot="post_close",
        run_date=day,
        started_at=published_at,
        status="ok",
    )
    db_session.add(slot_run)
    db_session.flush()
    article_body = "Secret paid article body that must not leak."
    article = IntelArticle(
        slot_run_id=slot_run.id,
        provider="tavily",
        url_key=f"paid-{uuid.uuid4()}",
        status="accepted",
        fetched_at=published_at,
        record={
            "title": "Paid article title",
            "body": article_body,
            "published_at": None,
            "url": "https://example.com/paid",
            "provider": "Excluded",
        },
    )
    db_session.add(article)
    db_session.flush()
    db_session.add(IntelArticleLink(article_id=article.id, identifier="AAPL", role="mover"))
    db_session.add(IntelArticleLink(article_id=article.id, theme="货币政策", role="macro"))
    db_session.commit()
    monkeypatch.setattr("app.core.agent_limits.quiet_retry_after", lambda _: None)
    headers = _agent_token(app_client, db_session)

    snap_resp = app_client.get(
        "/agent/v1/snapshots",
        headers=headers,
        params={"start": str(day), "end": str(day)},
    )
    assert snap_resp.status_code == 200, snap_resp.text
    assert snap_resp.json()["web_pages"]["portfolio"] == "https://portfonia.com/portfolio"

    intel_resp = app_client.get(
        "/agent/v1/intel",
        headers=headers,
        params={"date": str(day)},
    )
    assert intel_resp.status_code == 200, intel_resp.text
    intel_body = intel_resp.json()
    raw_text = intel_resp.text
    assert instrument_title not in raw_text
    assert article_body not in raw_text
    assert "Paid article title" not in raw_text
    assert intel_body["holdings"] == []
    assert intel_body["other"] == []
    assert intel_body["macro"] is not None
    assert intel_body["macro"]["source_report_id"] is None
    assert intel_body["macro"]["source_report_date"] is None
    themes = intel_body["macro"]["themes"]
    assert len(themes) >= 1
    matched = [h for theme in themes for h in theme["headlines"] if h["title"] == headline_title]
    assert len(matched) >= 1
    for theme in themes:
        assert theme["articles"] == []
        for h in theme["headlines"]:
            assert h["summary"] is None

    tok_resp = app_client.get("/agent/v1/token", headers=headers)
    assert tok_resp.status_code == 200
    assert tok_resp.json()["capabilities"]["snapshots"] is True
    assert tok_resp.json()["capabilities"]["intel"] is True


# Item 7: access.level and available_with_plans for no subscription, Basic, Advanced and Jade.
@pytest.mark.parametrize(
    ("sub_status", "sub_type", "expected_level", "expected_plans"),
    [
        ("inactive", None, "macro_headlines", ["daily", "jade"]),
        ("active", "weekly", "macro_headlines", ["daily", "jade"]),
        ("active", "daily", "holding_headlines", ["jade"]),
        ("active", "jade", "full", []),
    ],
)
def test_932_a7_intel_access_level(
    app_client: TestClient,
    db_session: Session,
    monkeypatch: pytest.MonkeyPatch,
    sub_status: str,
    sub_type: str | None,
    expected_level: str,
    expected_plans: list[str],
) -> None:
    user = seed_user(db_session, TEST_USER_ID)
    user.subscription_status = sub_status
    user.subscription_type = sub_type
    db_session.commit()
    monkeypatch.setattr("app.core.agent_limits.quiet_retry_after", lambda _: None)
    headers = _agent_token(app_client, db_session)

    resp = app_client.get("/agent/v1/intel", headers=headers, params={"date": str(today_et())})
    assert resp.status_code == 200, resp.text
    access = resp.json()["access"]
    assert access["level"] == expected_level
    assert [p["plan"] for p in access["available_with_plans"]] == expected_plans


# Item 8: Upload returns 403 without a subscription and creates no job; with an active one returns 202.
def test_932_a8_upload_requires_subscription(
    app_client: TestClient, db_session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    user = seed_user(db_session, TEST_USER_ID)
    user.subscription_status = "inactive"
    user.subscription_type = None
    db_session.commit()
    monkeypatch.setattr("app.routers.holdings.parse_holdings_upload.delay", MagicMock())

    denied = app_client.post(
        "/holdings/upload",
        files={"file": ("holdings.md", b"AAPL 10", "text/plain")},
    )
    assert denied.status_code == 403
    assert denied.json()["detail"] == "subscription_required"
    assert db_session.scalars(select(UploadJob)).all() == []

    user.subscription_status = "active"
    user.subscription_type = "weekly"
    db_session.commit()
    allowed = app_client.post(
        "/holdings/upload",
        files={"file": ("holdings.md", b"AAPL 10", "text/plain")},
    )
    assert allowed.status_code == 202


# Item 9: signup_credits_pending is "5.00" before verification and null after.
def test_932_a9_signup_credits_pending_in_account(
    app_client: TestClient, db_session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    user = seed_user(db_session, TEST_USER_ID, "pendingcred@example.com")
    user.email_verified_at = None
    db_session.commit()
    monkeypatch.setattr("app.core.agent_limits.quiet_retry_after", lambda _: None)
    headers = _agent_token(app_client, db_session)

    before = app_client.get("/agent/v1/account", headers=headers)
    assert before.status_code == 200
    assert before.json()["email_verified"] is False
    assert before.json()["signup_credits_pending"] == "5.00"
    assert before.json()["web_pages"]["portfolio"] == "https://portfonia.com/portfolio"

    sender = MagicMock(return_value="msg-acct")
    monkeypatch.setattr("app.services.email_verification.send_verification_email", sender)
    create_verification(db_session, email=user.email, purpose="account_email", user_id=user.id)
    token = sender.call_args.args[1]
    confirm_resp = app_client.post(
        "/email-verifications/confirm",
        json={"token": token, "altcha": _solved_email_altcha(app_client)},
    )
    assert confirm_resp.status_code == 200

    after = app_client.get("/agent/v1/account", headers=headers)
    assert after.status_code == 200
    assert after.json()["email_verified"] is True
    assert after.json()["signup_credits_pending"] is None


def test_932_forgot_password_routes_by_password_set(
    app_client: TestClient, db_session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("app.routers.auth.verify_forgot_password_solution", lambda _: True)
    recover = MagicMock()
    monkeypatch.setattr("app.routers.auth.request_password_reset", recover)
    verify_create = MagicMock()
    monkeypatch.setattr("app.routers.auth.create_verification", verify_create)

    no_pw = seed_user(db_session, uuid.uuid4(), "nopw@example.com")
    no_pw.password_set = False
    with_pw = seed_user(db_session, uuid.uuid4(), "haspw@example.com")
    with_pw.password_set = True
    db_session.commit()

    resp1 = app_client.post(
        "/auth/forgot-password",
        json={"email": no_pw.email, "altcha": "valid"},
    )
    assert resp1.status_code == 200
    assert resp1.json() == {"account_found": True}
    verify_create.assert_called_once()
    assert verify_create.call_args.kwargs["email"] == no_pw.email
    assert verify_create.call_args.kwargs["purpose"] == "account_email"
    assert verify_create.call_args.kwargs["user_id"] == no_pw.id
    recover.assert_not_called()

    verify_create.reset_mock()
    resp2 = app_client.post(
        "/auth/forgot-password",
        json={"email": with_pw.email, "altcha": "valid"},
    )
    assert resp2.status_code == 200
    assert resp2.json() == {"account_found": True}
    recover.assert_called_once()
    verify_create.assert_not_called()
