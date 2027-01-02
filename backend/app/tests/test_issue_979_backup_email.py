"""Acceptance tests for issue #979: verified backup email address."""

from __future__ import annotations

import hashlib
import uuid
from datetime import UTC, datetime, timedelta
from unittest.mock import MagicMock, patch

from alembic.config import Config
from alembic.script import ScriptDirectory
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.orm import Session

from alembic import command
from app.core.config import get_settings
from app.core.rate_limit import get_backend
from app.core.timezones import today_et
from app.models.email_verification import EmailVerification
from app.models.report import Report
from app.models.user import User
from app.services.api_tokens import new_token
from app.services.email_sender import send_report_email
from app.services.email_verification import (
    VerificationRejected,
    confirm_verification,
)
from app.services.unsubscribe import confirm_unsubscribe
from app.services.unsubscribe_token import create_token as create_unsubscribe_token
from app.services.user_directory import recipient_email_with_purpose
from app.services.user_scope import active_user_ids
from app.tasks.report_delivery_tasks import poll_report_delivery
from app.tests.conftest import TEST_USER_ID, seed_user


def _seed_verified_user(
    session: Session,
    user_id: uuid.UUID = TEST_USER_ID,
    *,
    email: str = "account@example.com",
    account_verified: bool = True,
    delivery_email: str | None = None,
    delivery_verified: bool = False,
    email_recipient: str = "account",
    subscription_status: str = "active",
    report_cadence: str = "weekly",
) -> User:
    now = datetime.now(UTC)
    user = seed_user(session, user_id, email=email)
    user.email_verified_at = now if account_verified else None
    user.delivery_email = delivery_email
    user.delivery_email_verified_at = now if (delivery_email and delivery_verified) else None
    user.subscription_status = subscription_status
    user.subscription_type = report_cadence if subscription_status == "active" else None
    user.report_cadence = report_cadence
    user.subscription_expires_on = today_et() + timedelta(days=30)
    if hasattr(user, "email_recipient"):
        user.email_recipient = email_recipient
    session.commit()
    return user


def _make_agent_token(
    session: Session, user_id: uuid.UUID, permission: str = "holdings_write"
) -> str:
    _, raw = new_token(session, user_id, f"test-{permission}", None, permission=permission)
    session.flush()
    return raw


def test_01_migration_email_recipient_backfill(alembic_cfg: Config) -> None:
    """Acceptance 1: user with verified delivery_email becomes 'backup', others 'account'."""
    script = ScriptDirectory.from_config(alembic_cfg)
    assert script.get_heads() == ["k98700000001"]

    command.upgrade(alembic_cfg, "k97000000002")
    engine = create_engine(get_settings().database_url)
    u_backup = uuid.uuid4()
    u_account = uuid.uuid4()
    u_unverified_backup = uuid.uuid4()
    try:
        assert "email_recipient" not in {c["name"] for c in inspect(engine).get_columns("users")}
        now = datetime.now(UTC)
        with engine.begin() as conn:
            for uid, deliv, deliv_at in [
                (u_backup, "b1@example.com", now),
                (u_account, None, None),
                (u_unverified_backup, "b2@example.com", None),
            ]:
                conn.execute(
                    text(
                        """
                        INSERT INTO users (
                            id, auth_provider, auth_subject, email, status,
                            locale, base_currency, report_cadence,
                            delivery_email, delivery_email_verified_at
                        ) VALUES (
                            :id, 'supabase', :sub, :email, 'active',
                            'en', 'USD', 'none',
                            :deliv, :deliv_at
                        )
                        """
                    ),
                    {
                        "id": uid,
                        "sub": f"mig-{uid}",
                        "email": f"mig-{uid}@example.com",
                        "deliv": deliv,
                        "deliv_at": deliv_at,
                    },
                )

        command.upgrade(alembic_cfg, "head")
        with engine.connect() as conn:
            rows: dict[uuid.UUID, str] = {
                row[0]: str(row[1])
                for row in conn.execute(
                    text("SELECT id, email_recipient FROM users WHERE id = ANY(:ids)"),
                    {"ids": [u_backup, u_account, u_unverified_backup]},
                ).all()
            }
            assert rows[u_backup] == "backup"
            assert rows[u_account] == "account"
            assert rows[u_unverified_backup] == "account"

        command.downgrade(alembic_cfg, "k97000000002")
        assert "email_recipient" not in {c["name"] for c in inspect(engine).get_columns("users")}
    finally:
        command.upgrade(alembic_cfg, "head")
        with engine.begin() as conn:
            conn.execute(
                text("DELETE FROM users WHERE id = ANY(:ids)"),
                {"ids": [u_backup, u_account, u_unverified_backup]},
            )
        engine.dispose()


def test_02_confirm_backup_sets_recipient_and_queues_notice(db_session: Session) -> None:
    """Acceptance 2: confirming a backup sets address, email_recipient='backup', queues one notice."""
    user = _seed_verified_user(db_session, account_verified=True)
    raw_token = "backup-confirm-tok-979"
    now = datetime.now(UTC)
    db_session.add(
        EmailVerification(
            user_id=user.id,
            purpose="delivery_email",
            email="backup@example.com",
            token_hash=hashlib.sha256(raw_token.encode()).hexdigest(),
            status="pending",
            expires_at=now + timedelta(hours=24),
            last_sent_at=now,
            resend_count=0,
        )
    )
    db_session.commit()

    with (
        patch(
            "app.services.email_verification.verify_email_verification_solution",
            return_value=True,
        ),
        patch("app.tasks.notification_tasks.send_email_recipient_notice_task.delay") as mock_notice,
    ):
        confirm_verification(db_session, token=raw_token, altcha_payload="ok")

    db_session.refresh(user)
    assert user.delivery_email == "backup@example.com"
    assert user.delivery_email_verified_at is not None
    assert user.email_recipient == "backup"
    mock_notice.assert_called_once()


def test_03_address_resolution_content_and_notice(db_session: Session) -> None:
    """Acceptance 3: chosen verified; chosen unverified falls back to other; none -> content None, notice account."""
    from app.services.user_directory import notice_recipient_with_purpose

    user = _seed_verified_user(
        db_session,
        email="acct@example.com",
        account_verified=True,
        delivery_email="bak@example.com",
        delivery_verified=True,
        email_recipient="account",
    )
    assert recipient_email_with_purpose(db_session, user.id) == (
        "acct@example.com",
        "account_email",
    )

    user.email_recipient = "backup"
    db_session.flush()
    assert recipient_email_with_purpose(db_session, user.id) == (
        "bak@example.com",
        "delivery_email",
    )

    # Chosen unverified, other verified -> falls back to other
    user.delivery_email_verified_at = None
    db_session.flush()
    assert recipient_email_with_purpose(db_session, user.id) == (
        "acct@example.com",
        "account_email",
    )

    # Paused (none) -> content None, notice = verified account
    user.email_recipient = "none"
    db_session.flush()
    assert recipient_email_with_purpose(db_session, user.id) is None
    assert notice_recipient_with_purpose(db_session, user.id) == (
        "acct@example.com",
        "account_email",
    )


def test_04_select_unverified_backup_returns_409(
    app_client: TestClient, db_session: Session
) -> None:
    """Acceptance 4: selecting an unverified backup returns 409 email_not_verified."""
    _seed_verified_user(
        db_session,
        account_verified=True,
        delivery_email="bak@example.com",
        delivery_verified=False,
    )
    resp = app_client.put("/me/email-recipient", json={"recipient": "backup"})
    assert resp.status_code == 409
    assert resp.json()["detail"] == "email_not_verified"


def test_05_add_backup_validation_conflict_and_replace_pending(
    app_client: TestClient, db_session: Session
) -> None:
    """Acceptance 5: equal to account -> 422; different while set -> 409; pending can be replaced."""
    user = _seed_verified_user(db_session, email="acct@example.com", account_verified=True)

    # Malformed domains -> 422
    for bad in ("a@b..com", "name@example.com,"):
        r_bad = app_client.post("/me/backup-email", json={"email": bad})
        assert r_bad.status_code == 422
        assert r_bad.json()["detail"] == "invalid_email"

    # Same as account -> 422
    r_same = app_client.post("/me/backup-email", json={"email": "ACCT@example.com"})
    assert r_same.status_code == 422
    assert r_same.json()["detail"] == "same_as_account"

    # Pending address can be replaced by a different address
    now = datetime.now(UTC)
    db_session.add(
        EmailVerification(
            user_id=user.id,
            purpose="delivery_email",
            email="pending1@example.com",
            token_hash=hashlib.sha256(b"p1").hexdigest(),
            status="pending",
            expires_at=now + timedelta(hours=24),
            last_sent_at=now - timedelta(minutes=5),
            resend_count=0,
        )
    )
    db_session.commit()
    r_replace = app_client.post("/me/backup-email", json={"email": "pending2@example.com"})
    assert r_replace.status_code == 200
    assert r_replace.json()["backup_email"] == "pending2@example.com"
    assert r_replace.json()["backup_email_status"] == "pending"

    # Different address while delivery_email is set -> 409
    user.delivery_email = "existing@example.com"
    user.delivery_email_verified_at = now
    db_session.commit()
    r_conflict = app_client.post("/me/backup-email", json={"email": "other@example.com"})
    assert r_conflict.status_code == 409
    assert r_conflict.json()["detail"] == "backup_email_exists"


def test_06_remove_receiving_backup_switches_to_account_and_supersedes_pending(
    app_client: TestClient, db_session: Session
) -> None:
    """Acceptance 6: removing receiving backup returns to account and pending link no longer works."""
    user = _seed_verified_user(
        db_session,
        email="acct@example.com",
        account_verified=True,
        delivery_email="bak@example.com",
        delivery_verified=True,
        email_recipient="backup",
    )
    raw_token = "pending-superseded-tok-979"
    now = datetime.now(UTC)
    pending = EmailVerification(
        user_id=user.id,
        purpose="delivery_email",
        email="bak@example.com",
        token_hash=hashlib.sha256(raw_token.encode()).hexdigest(),
        status="pending",
        expires_at=now + timedelta(hours=24),
        last_sent_at=now,
        resend_count=0,
    )
    db_session.add(pending)
    db_session.commit()

    resp = app_client.delete("/me/backup-email")
    assert resp.status_code == 200
    body = resp.json()
    assert body["recipient"] == "account"
    assert body["backup_email"] is None
    assert body["backup_email_status"] == "none"

    db_session.refresh(user)
    assert user.email_recipient == "account"
    db_session.refresh(pending)
    assert pending.status == "superseded"

    with patch(
        "app.services.email_verification.verify_email_verification_solution",
        return_value=True,
    ):
        try:
            confirm_verification(db_session, token=raw_token, altcha_payload="ok")
            raise AssertionError("expected VerificationRejected")
        except VerificationRejected:
            pass


def test_07_remove_backup_unverified_account_requires_confirm(
    app_client: TestClient, db_session: Session
) -> None:
    """Acceptance 7: removing with unverified account returns 409 without confirm, succeeds with confirm=true."""
    _seed_verified_user(
        db_session,
        email="acct@example.com",
        account_verified=False,
        delivery_email="bak@example.com",
        delivery_verified=True,
        email_recipient="backup",
    )
    r_no_confirm = app_client.delete("/me/backup-email")
    assert r_no_confirm.status_code == 409
    assert r_no_confirm.json()["detail"] == "confirmation_required"

    r_confirm = app_client.delete("/me/backup-email?confirm=true")
    assert r_confirm.status_code == 200
    body = r_confirm.json()
    assert body["backup_email"] is None
    assert body["recipient"] == "none"


def test_08_unsubscribe_sets_none_keeps_timestamps_and_subscription(db_session: Session) -> None:
    """Acceptance 8: unsubscribing receiving address sets none, keeps timestamps & sub; other address no-op."""
    user = _seed_verified_user(
        db_session,
        email="acct@example.com",
        account_verified=True,
        delivery_email="bak@example.com",
        delivery_verified=True,
        email_recipient="backup",
        subscription_status="active",
    )
    acct_ts = user.email_verified_at
    bak_ts = user.delivery_email_verified_at

    # Token for non-receiving address changes nothing
    tok_other = create_unsubscribe_token(
        user_id=user.id, purpose="account_email", email="acct@example.com"
    )
    confirm_unsubscribe(db_session, token=tok_other)
    db_session.refresh(user)
    assert user.email_recipient == "backup"
    assert user.email_verified_at == acct_ts
    assert user.delivery_email_verified_at == bak_ts
    assert user.subscription_cancel_pending is False

    # Token for receiving address sets none, keeps timestamps and subscription
    tok_recv = create_unsubscribe_token(
        user_id=user.id, purpose="delivery_email", email="bak@example.com"
    )
    confirm_unsubscribe(db_session, token=tok_recv)
    db_session.refresh(user)
    assert user.email_recipient == "none"
    assert user.email_verified_at == acct_ts
    assert user.delivery_email_verified_at == bak_ts
    assert user.subscription_status == "active"
    assert user.subscription_cancel_pending is False


def test_09_complaint_sets_none_bounce_does_not(db_session: Session) -> None:
    """Acceptance 9: complaint on receiving address sets none; bounce does not."""
    u_bounce = _seed_verified_user(
        db_session,
        user_id=uuid.uuid4(),
        email="b-acct@example.com",
        account_verified=True,
        delivery_email="b-bak@example.com",
        delivery_verified=True,
        email_recipient="backup",
    )
    u_complain = _seed_verified_user(
        db_session,
        user_id=uuid.uuid4(),
        email="c-acct@example.com",
        account_verified=True,
        delivery_email="c-bak@example.com",
        delivery_verified=True,
        email_recipient="backup",
    )
    now = datetime.now(UTC)
    r_bounce = Report(
        user_id=u_bounce.id,
        report_date=today_et(),
        report_type="weekly",
        session_node="manual",
        period_start=now - timedelta(hours=1),
        period_end=now,
        status="success",
        provider_message_id="msg-bounce",
        recipient_email="b-bak@example.com",
        recipient_purpose="delivery_email",
    )
    r_complain = Report(
        user_id=u_complain.id,
        report_date=today_et(),
        report_type="weekly",
        session_node="manual",
        period_start=now - timedelta(hours=1),
        period_end=now,
        status="success",
        provider_message_id="msg-complain",
        recipient_email="c-bak@example.com",
        recipient_purpose="delivery_email",
    )
    db_session.add_all([r_bounce, r_complain])
    db_session.commit()

    def _run_poll(report_id: uuid.UUID, event: str) -> str:
        fake_resp = MagicMock()
        fake_resp.status_code = 200
        fake_resp.json.return_value = {"last_event": event}
        fake_client = MagicMock()
        fake_client.__enter__.return_value.get.return_value = fake_resp
        fake_settings = MagicMock()
        fake_settings.RESEND_ALL_ACCESS_API_KEY.get_secret_value.return_value = "re_test"
        with (
            patch("app.tasks.report_delivery_tasks.get_settings", return_value=fake_settings),
            patch("app.tasks.report_delivery_tasks.httpx.Client", return_value=fake_client),
            patch("app.services.email_sender.send_ops_alert"),
        ):
            return str(poll_report_delivery.run(str(report_id)))

    assert _run_poll(r_bounce.id, "bounced") == "auto_revoked_bounced"
    db_session.refresh(u_bounce)
    assert u_bounce.delivery_email_verified_at is None
    assert u_bounce.email_recipient == "backup"
    assert recipient_email_with_purpose(db_session, u_bounce.id) == (
        "b-acct@example.com",
        "account_email",
    )

    assert _run_poll(r_complain.id, "complained") == "auto_revoked_complained"
    db_session.refresh(u_complain)
    assert u_complain.delivery_email_verified_at is None
    assert u_complain.email_recipient == "none"
    assert recipient_email_with_purpose(db_session, u_complain.id) is None


def test_10_paused_subscriber_in_fanout_and_send_report_skips_silently(
    db_session: Session,
) -> None:
    """Acceptance 10: active subscriber with emails off is in fan-out; send_report_email returns True, no Ops alert."""
    user = _seed_verified_user(
        db_session,
        account_verified=True,
        email_recipient="none",
        subscription_status="active",
        report_cadence="weekly",
    )
    assert user.id in active_user_ids(db_session, "weekly")

    now = datetime.now(UTC)
    report = Report(
        user_id=user.id,
        report_date=today_et(),
        report_type="weekly",
        session_node="manual",
        period_start=now - timedelta(hours=1),
        period_end=now,
        status="success",
        report_md="# Briefing\n\nBody",
    )
    db_session.add(report)
    db_session.flush()

    with (
        patch("app.services.email_sender.send_ops_alert") as mock_alert,
        patch("app.services.email_sender.httpx.Client") as mock_http,
    ):
        ok = send_report_email(report, db_session)
    assert ok is True
    assert report.email_sent_at is None
    mock_alert.assert_not_called()
    mock_http.assert_not_called()


def test_11_send_overview_409_when_paused_and_no_cooldown_claimed(
    app_client: TestClient, db_session: Session
) -> None:
    """Acceptance 11: POST /portfolio/send-overview returns 409 with emails off and claims no cooldown."""
    user = _seed_verified_user(db_session, account_verified=True, email_recipient="none")
    resp = app_client.post("/portfolio/send-overview")
    assert resp.status_code == 409
    assert resp.json()["detail"] == "no_email_recipient"
    # Cooldown was not claimed
    assert get_backend().ttl(f"rl:portfolio_overview:{user.id}") <= 0


def test_12_agent_permissions_and_paused_guidance(
    app_client: TestClient, db_session: Session
) -> None:
    """Acceptance 12: agent writes 403 for read_only; GET /agent/v1/account returns paused guidance."""
    user = _seed_verified_user(
        db_session, account_verified=True, email_recipient="none", subscription_status="inactive"
    )
    ro_tok = _make_agent_token(db_session, user.id, permission="read_only")
    rw_tok = _make_agent_token(db_session, user.id, permission="holdings_write")

    # Read-only token can read /agent/v1/account and sees paused guidance
    r_acct = app_client.get("/agent/v1/account", headers={"Authorization": f"Bearer {ro_tok}"})
    assert r_acct.status_code == 200
    delivery = r_acct.json()["email_delivery"]
    assert delivery["paused"] is True
    assert delivery["recipient"] == "none"
    assert any(
        "unsubscribed" in step and "still charges" in step for step in delivery["next_steps"]
    )

    # Read-only token gets 403 holdings_write_required on all three write routes
    for method, path, body in [
        ("PUT", "/agent/v1/email-recipient", {"recipient": "account"}),
        ("POST", "/agent/v1/backup-email", {"email": "bak@example.com"}),
        ("DELETE", "/agent/v1/backup-email", None),
    ]:
        r = app_client.request(
            method, path, json=body, headers={"Authorization": f"Bearer {ro_tok}"}
        )
        assert r.status_code == 403
        assert r.json()["detail"]["code"] == "holdings_write_required"

    # holdings_write token can switch recipient back on without a subscription
    r_ok = app_client.put(
        "/agent/v1/email-recipient",
        json={"recipient": "account"},
        headers={"Authorization": f"Bearer {rw_tok}"},
    )
    assert r_ok.status_code == 200
    assert r_ok.json()["recipient"] == "account"
    assert r_ok.json()["paused"] is False


def test_13_change_notice_names_its_own_address_even_if_paused_before_task_runs(
    db_session: Session,
) -> None:
    """Review item 3/12: notice task uses the passed new_recipient even if emails turned off."""
    from app.tasks.notification_tasks import send_email_recipient_notice_task

    user = _seed_verified_user(
        db_session,
        email="acct@example.com",
        account_verified=True,
        delivery_email="bak@example.com",
        delivery_verified=True,
        email_recipient="none",
    )
    with patch(
        "app.services.email_sender.send_email_recipient_notice", return_value=True
    ) as mock_send:
        send_email_recipient_notice_task.run(str(user.id), "bak@example.com", "2026-12-31 01:00 ET")
    mock_send.assert_called_once()
    assert mock_send.call_args.args[0] == "acct@example.com"
    assert mock_send.call_args.kwargs["new_recipient"] == "bak@example.com"


def test_14_ops_send_and_rerun_409_when_paused_and_keep_metadata(
    app_client: TestClient, db_session: Session
) -> None:
    """Review item 4/12: Ops send and rerun(resend=true) return 409 and preserve metadata."""
    from app.tests.test_admin_router import _headers

    user = _seed_verified_user(
        db_session,
        email="acct@example.com",
        account_verified=True,
        email_recipient="none",
    )
    now = datetime.now(UTC)
    unsent = Report(
        user_id=user.id,
        report_date=today_et(),
        report_type="weekly",
        session_node="manual",
        period_start=now - timedelta(hours=1),
        period_end=now,
        status="success",
        report_md="# Body",
    )
    sent = Report(
        user_id=user.id,
        report_date=today_et() - timedelta(days=1),
        report_type="weekly",
        session_node="manual",
        period_start=now - timedelta(hours=25),
        period_end=now - timedelta(hours=24),
        status="success",
        report_md="# Old",
        email_sent_at=now - timedelta(hours=24),
        provider_message_id="prov-keep-1",
    )
    db_session.add_all([unsent, sent])
    db_session.commit()

    r_send = app_client.post(f"/admin/users/{user.id}/reports/{unsent.id}/send", headers=_headers())
    assert r_send.status_code == 409
    assert r_send.json()["detail"] == "User has turned off emails"

    r_rerun = app_client.post(
        f"/admin/users/{user.id}/reports/{sent.id}/rerun",
        json={"mode": "render", "resend": True},
        headers=_headers(),
    )
    assert r_rerun.status_code == 409
    assert r_rerun.json()["detail"] == "User has turned off emails"

    db_session.refresh(sent)
    assert sent.email_sent_at is not None
    assert sent.provider_message_id == "prov-keep-1"


def test_15_expired_pending_backup_gives_unverified_and_paused_unverified_steps(
    db_session: Session,
) -> None:
    """Review item 7/8/12: expired pending row -> unverified; paused + unverified includes both steps."""
    from app.services import email_recipient

    user = _seed_verified_user(
        db_session,
        email="acct@example.com",
        account_verified=False,
        delivery_email="bak@example.com",
        delivery_verified=False,
        email_recipient="none",
    )
    now = datetime.now(UTC)
    db_session.add(
        EmailVerification(
            user_id=user.id,
            purpose="delivery_email",
            email="bak@example.com",
            token_hash=hashlib.sha256(b"expired-pending-979").hexdigest(),
            status="pending",
            expires_at=now - timedelta(hours=1),
            last_sent_at=now - timedelta(hours=49),
            resend_count=0,
        )
    )
    db_session.commit()

    delivery = email_recipient.state(db_session, user)
    assert delivery.backup_email_status == "unverified"
    assert delivery.paused is True
    assert delivery.next_steps[0].startswith(
        "Emails are off because the user unsubscribed or reported an email as spam."
    )
    assert any(step.startswith("No address is verified") for step in delivery.next_steps[1:])
    assert any(
        step.startswith("The backup address is not verified.") for step in delivery.next_steps
    )
