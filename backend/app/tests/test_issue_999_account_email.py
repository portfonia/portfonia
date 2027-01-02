"""Tests for issue #999 PR A: change account email with verification or backup swap."""

from __future__ import annotations

import time
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from unittest.mock import MagicMock, call, patch

import pytest
from alembic.config import Config
from alembic.script import ScriptDirectory
from fastapi.testclient import TestClient
from httpx import Response
from sqlalchemy import create_engine, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from alembic import command
from app.core.config import get_settings
from app.core.database import get_session
from app.core.deps import Principal, current_principal
from app.main import app
from app.models.credit_ledger import CreditLedgerEntry
from app.models.email_verification import EmailVerification
from app.models.user import User
from app.services.auth_provider import AccessTokenClaims, AuthProviderError
from app.services.credit_ledger import grant_signup_credits
from app.services.email_verification import signup_credits_pending
from app.tests.conftest import seed_user


def _make_user(
    session: Session,
    *,
    email: str,
    account_verified: bool = True,
    delivery_email: str | None = None,
    delivery_verified: bool = False,
    email_recipient: str = "account",
) -> User:
    now = datetime.now(UTC)
    user = seed_user(session, uuid.uuid4(), email=email)
    user.email_verified_at = now if account_verified else None
    user.delivery_email = delivery_email
    user.delivery_email_verified_at = now if (delivery_email and delivery_verified) else None
    user.email_recipient = email_recipient
    session.commit()
    return user


@contextmanager
def _client_for(db_session: Session, user: User) -> Iterator[TestClient]:
    def _override_session() -> Iterator[Session]:
        yield db_session

    def _override_principal() -> Principal:
        return Principal(user_id=user.id, email=user.email, session_id="sess-999")

    app.dependency_overrides[get_session] = _override_session
    app.dependency_overrides[current_principal] = _override_principal
    try:
        with TestClient(app) as client:
            yield client
    finally:
        app.dependency_overrides.clear()


@dataclass
class _Harness:
    verify_password: MagicMock
    set_auth_email: MagicMock
    notice: MagicMock
    ops_alert: MagicMock
    captured: dict[str, str] = field(default_factory=dict)


@pytest.fixture
def harness() -> Iterator[_Harness]:
    captured: dict[str, str] = {}

    def _fake_send(email: str, token: str, **kwargs: object) -> str:
        captured["email"] = email
        captured["token"] = token
        captured["variant"] = str(kwargs.get("variant"))
        return "resend-msg-999"

    with (
        patch("app.routers.me.verify_user_password", return_value=True) as mock_pw,
        patch("app.services.account_email.set_auth_email") as mock_auth,
        patch("app.services.email_verification.send_verification_email", side_effect=_fake_send),
        patch("app.tasks.email_verification_tasks.poll_email_verification_delivery.apply_async"),
        patch(
            "app.services.email_verification.verify_email_verification_solution",
            return_value=True,
        ),
        patch(
            "app.tasks.notification_tasks.send_account_email_changed_notice_task.delay"
        ) as mock_notice,
        patch("app.services.account_email.send_ops_alert") as mock_alert,
    ):
        yield _Harness(
            verify_password=mock_pw,
            set_auth_email=mock_auth,
            notice=mock_notice,
            ops_alert=mock_alert,
            captured=captured,
        )


def _request_change(
    db_session: Session,
    user: User,
    email: str,
    *,
    password: str | None = "pw",
    passkey_token: str | None = None,
) -> Response:
    payload: dict[str, str] = {"email": email}
    if password is not None:
        payload["password"] = password
    if passkey_token is not None:
        payload["passkey_token"] = passkey_token
    with _client_for(db_session, user) as client:
        resp: Response = client.post("/me/account-email", json=payload)
        return resp


def _confirm_link(db_session: Session, user: User, token: str) -> Response:
    with _client_for(db_session, user) as client:
        resp: Response = client.post(
            "/email-verifications/confirm", json={"token": token, "altcha": "ok"}
        )
        return resp


def test_01_swap_verified_backup_email(db_session: Session, harness: _Harness) -> None:
    """Acceptance 1 & 8 (verified): worked example swap and old-address notice."""
    user = _make_user(
        db_session,
        email="a@x.com",
        account_verified=True,
        delivery_email="b@y.com",
        delivery_verified=True,
        email_recipient="backup",
    )
    old_acct_ts = datetime.now(UTC) - timedelta(days=2)
    old_backup_ts = datetime.now(UTC) - timedelta(days=1)
    user.email_verified_at = old_acct_ts
    user.delivery_email_verified_at = old_backup_ts
    db_session.commit()
    assert old_acct_ts != old_backup_ts

    resp = _request_change(db_session, user, "b@y.com")
    assert resp.status_code == 200
    assert resp.json() == {"status": "changed"}
    harness.set_auth_email.assert_called_once_with(user.auth_subject, "b@y.com")
    harness.notice.assert_called_once()
    assert harness.notice.call_args.args[1] == "a@x.com"

    db_session.refresh(user)
    assert user.email == "b@y.com"
    assert user.email_verified_at == old_backup_ts
    assert user.delivery_email == "a@x.com"
    assert user.delivery_email_verified_at == old_acct_ts
    assert user.email_recipient == "account"
    rows = db_session.scalars(
        select(EmailVerification).where(EmailVerification.user_id == user.id)
    ).all()
    assert rows == []


def test_02_new_address_request_and_confirm(db_session: Session, harness: _Harness) -> None:
    """Acceptance 2: new address creates pending verification, confirm updates row."""
    user = _make_user(
        db_session,
        email="a@x.com",
        account_verified=True,
        delivery_email="b@y.com",
        delivery_verified=True,
        email_recipient="backup",
    )

    now = datetime.now(UTC)
    undeliverable = EmailVerification(
        user_id=user.id,
        purpose="new_account_email",
        email="bounced@z.com",
        token_hash=f"bounced-{user.id}",
        status="undeliverable",
        expires_at=now + timedelta(hours=48),
        last_sent_at=now - timedelta(minutes=5),
    )
    db_session.add(undeliverable)
    db_session.commit()

    resp = _request_change(db_session, user, "c@z.com")
    assert resp.status_code == 200
    assert resp.json() == {"status": "verification_sent"}
    assert harness.captured["variant"] == "new_account_email"

    db_session.refresh(undeliverable)
    assert undeliverable.status == "superseded"

    db_session.refresh(user)
    assert user.email == "a@x.com"
    assert user.delivery_email == "b@y.com"
    assert user.email_recipient == "backup"

    with _client_for(db_session, user) as client:
        pending = client.get("/me").json()["pending_email_verifications"]
        assert len(pending) == 1
        assert pending[0]["purpose"] == "new_account_email"
        assert pending[0]["email"] == "c@z.com"

        status_body = client.get(
            "/email-verifications/status", params={"token": harness.captured["token"]}
        ).json()
        assert status_body["becomes_account_email"] is True
        assert status_body["needs_password"] is False

    confirm_resp = _confirm_link(db_session, user, harness.captured["token"])
    assert confirm_resp.status_code == 200
    assert confirm_resp.json() == {"email": "c@z.com"}
    harness.set_auth_email.assert_called_once_with(user.auth_subject, "c@z.com")
    harness.notice.assert_called_once()

    db_session.refresh(user)
    assert user.email == "c@z.com"
    assert user.email_verified_at is not None
    assert user.delivery_email == "b@y.com"
    assert user.email_recipient == "account"


@pytest.mark.parametrize("mode", ["swap", "new_address"])
def test_03_recipient_none_preserved(db_session: Session, harness: _Harness, mode: str) -> None:
    """Acceptance 3: email_recipient='none' stays 'none' on swap and new address."""
    user = _make_user(
        db_session,
        email=f"{mode}-1@x.com",
        account_verified=True,
        delivery_email=f"{mode}-2@y.com" if mode == "swap" else None,
        delivery_verified=(mode == "swap"),
        email_recipient="none",
    )
    target = f"{mode}-2@y.com" if mode == "swap" else f"{mode}-2@z.com"
    assert _request_change(db_session, user, target).status_code == 200
    if mode == "new_address":
        assert _confirm_link(db_session, user, harness.captured["token"]).status_code == 200

    db_session.refresh(user)
    assert user.email == target
    assert user.email_recipient == "none"


def test_04_taken_email_refused_on_request_swap_and_confirm(
    db_session: Session, harness: _Harness
) -> None:
    """Acceptance 4: another user's email returns 409 on request/swap; 400 and no Auth on confirm."""
    _make_user(db_session, email="taken@x.com", account_verified=True)
    _make_user(db_session, email="other-taken@x.com", account_verified=True)
    user = _make_user(
        db_session,
        email="owner@x.com",
        account_verified=True,
        delivery_email="taken@x.com",
        delivery_verified=True,
        email_recipient="backup",
    )
    resp_other = _request_change(db_session, user, "other-taken@x.com")
    assert resp_other.status_code == 409
    assert resp_other.json()["detail"] == "email_unavailable"
    harness.set_auth_email.assert_not_called()

    resp = _request_change(db_session, user, "taken@x.com")
    assert resp.status_code == 409
    assert resp.json()["detail"] == "email_unavailable"
    harness.set_auth_email.assert_not_called()

    # Race: address becomes taken between request and confirmation.
    assert _request_change(db_session, user, "race@x.com").status_code == 200
    _make_user(db_session, email="race@x.com", account_verified=True)
    r_confirm = _confirm_link(db_session, user, harness.captured["token"])
    assert r_confirm.status_code == 400
    harness.set_auth_email.assert_not_called()


def test_05_wrong_password_or_stale_passkey_rejected(
    db_session: Session, harness: _Harness
) -> None:
    """Acceptance 5: wrong password or passkey older than 5 minutes returns 403, nothing changed."""
    user = _make_user(
        db_session,
        email="auth@x.com",
        account_verified=True,
        delivery_email="bak@y.com",
        delivery_verified=True,
    )
    harness.verify_password.return_value = False
    r_pw = _request_change(db_session, user, "bak@y.com", password="wrong")
    assert r_pw.status_code == 403
    assert r_pw.json()["detail"] == "password_incorrect"
    harness.set_auth_email.assert_not_called()

    stale_claims = AccessTokenClaims(
        sub=user.auth_subject or "",
        session_id="pk-sess",
        authenticated_at=time.time() - 400,
        email=user.email,
        passkey_at=time.time() - 400,
    )
    with patch("app.routers.me.verify_access_token", return_value=stale_claims):
        r_pk = _request_change(
            db_session, user, "bak@y.com", password=None, passkey_token="stale-jwt"
        )
    assert r_pk.status_code == 403
    assert r_pk.json()["detail"] == "passkey_invalid"
    harness.set_auth_email.assert_not_called()

    db_session.refresh(user)
    assert user.email == "auth@x.com"


def test_06_auth_failure_rolls_back_restores_and_alerts_on_double_failure(
    db_session: Session, harness: _Harness
) -> None:
    """Acceptance 6: Auth failure leaves row unchanged, restores old email, alerts if restore fails."""
    user = _make_user(
        db_session,
        email="orig@x.com",
        account_verified=True,
        delivery_email="bak@y.com",
        delivery_verified=True,
    )
    calls: list[tuple[str, str]] = []

    def _fail_first(sub: str, email: str) -> None:
        calls.append((sub, email))
        if len(calls) == 1:
            raise AuthProviderError("timeout")

    harness.set_auth_email.side_effect = _fail_first
    assert _request_change(db_session, user, "bak@y.com").status_code == 502
    assert calls == [(user.auth_subject, "bak@y.com"), (user.auth_subject, "orig@x.com")]
    harness.ops_alert.assert_not_called()
    db_session.refresh(user)
    assert user.email == "orig@x.com"

    # Confirm path: both set_auth_email and restore fail -> 503, record stays pending, one ops alert.
    assert _request_change(db_session, user, "newfail@z.com").status_code == 200
    harness.set_auth_email.reset_mock()
    harness.set_auth_email.side_effect = AuthProviderError("down")
    assert _confirm_link(db_session, user, harness.captured["token"]).status_code == 503
    assert harness.set_auth_email.call_args_list == [
        call(user.auth_subject, "newfail@z.com"),
        call(user.auth_subject, "orig@x.com"),
    ]
    harness.ops_alert.assert_called_once()
    alert_args = " ".join(str(a) for a in harness.ops_alert.call_args.args)
    assert str(user.id) in alert_args
    assert "orig@x.com" not in alert_args
    assert "newfail@z.com" not in alert_args

    db_session.refresh(user)
    assert user.email == "orig@x.com"
    ver = db_session.scalar(
        select(EmailVerification).where(
            EmailVerification.user_id == user.id,
            EmailVerification.purpose == "new_account_email",
        )
    )
    assert ver is not None
    assert ver.status == "pending"


@pytest.mark.parametrize("mode", ["already_granted", "unverified_swap", "unverified_new"])
def test_07_signup_grant_once_per_user(db_session: Session, harness: _Harness, mode: str) -> None:
    """Acceptance 7: granted user gets no second grant; unverified never-granted gets one."""
    is_swap = mode != "unverified_new"
    user = _make_user(
        db_session,
        email=f"{mode}@x.com",
        account_verified=(mode == "already_granted"),
        delivery_email=f"{mode}-bak@y.com" if is_swap else None,
        delivery_verified=is_swap,
    )
    if mode == "already_granted":
        assert grant_signup_credits(db_session, user) is not None
        db_session.commit()

    target = f"{mode}-bak@y.com" if is_swap else f"{mode}-new@z.com"
    assert _request_change(db_session, user, target).status_code == 200
    if not is_swap:
        assert _confirm_link(db_session, user, harness.captured["token"]).status_code == 200

    db_session.refresh(user)
    if mode == "already_granted":
        verified_at = user.email_verified_at
        user.email_verified_at = None
        assert signup_credits_pending(db_session, user) is None
        user.email_verified_at = verified_at
        db_session.commit()
    grant_rows = db_session.scalars(
        select(CreditLedgerEntry).where(
            CreditLedgerEntry.user_id == user.id,
            CreditLedgerEntry.reason == "signup_grant",
        )
    ).all()
    assert len(grant_rows) == 1
    assert user.credit_gift_balance == Decimal("5.00")


def test_08_old_address_notice_skipped_when_unverified(
    db_session: Session, harness: _Harness
) -> None:
    """Acceptance 8 (unverified): notice is not enqueued when old address was unverified."""
    user = _make_user(
        db_session,
        email="unv-old@x.com",
        account_verified=False,
        delivery_email="unv-bak@y.com",
        delivery_verified=True,
    )
    assert _request_change(db_session, user, "unv-bak@y.com").status_code == 200
    harness.notice.assert_not_called()


def test_10_migration_new_account_email_upgrade_and_downgrade(alembic_cfg: Config) -> None:
    """Acceptance 10: migration upgrades and downgrades on real Postgres."""
    script = ScriptDirectory.from_config(alembic_cfg)
    assert script.get_heads() == ["k10000000001"]

    command.upgrade(alembic_cfg, "k99900000001")
    engine = create_engine(get_settings().database_url)
    uid = uuid.uuid4()
    now = datetime.now(UTC)
    insert_ver = text(
        "INSERT INTO email_verifications "
        "(id, user_id, purpose, email, token_hash, status, expires_at, last_sent_at) "
        "VALUES (:vid, :uid, 'new_account_email', :email, :th, 'pending', :exp, :now)"
    )
    try:
        with engine.begin() as conn:
            conn.execute(
                text(
                    "INSERT INTO users "
                    "(id, auth_provider, auth_subject, email, status, locale, base_currency, report_cadence) "
                    "VALUES (:id, 'supabase', :sub, 'mig999@example.com', 'active', 'en', 'USD', 'none')"
                ),
                {"id": uid, "sub": f"sub-{uid}"},
            )
            conn.execute(
                insert_ver,
                {
                    "vid": uuid.uuid4(),
                    "uid": uid,
                    "email": "new999@example.com",
                    "th": f"hash-{uid}",
                    "exp": now + timedelta(hours=48),
                    "now": now,
                },
            )

        command.downgrade(alembic_cfg, "k98700000001")
        with engine.begin() as conn:
            count = conn.execute(
                text("SELECT COUNT(*) FROM email_verifications WHERE purpose = 'new_account_email'")
            ).scalar_one()
            assert count == 0
            with pytest.raises(IntegrityError):
                conn.execute(
                    insert_ver,
                    {
                        "vid": uuid.uuid4(),
                        "uid": uid,
                        "email": "new999b@example.com",
                        "th": f"hash2-{uid}",
                        "exp": now + timedelta(hours=48),
                        "now": now,
                    },
                )
        command.upgrade(alembic_cfg, "k99900000001")
    finally:
        engine.dispose()
