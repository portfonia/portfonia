"""Acceptance tests for issue #987: account retention warnings, deletion and refund-window notice."""

from __future__ import annotations

import uuid
from datetime import date, datetime, timedelta
from decimal import Decimal
from unittest.mock import MagicMock, patch

import pytest
from alembic.config import Config
from celery.schedules import crontab  # type: ignore[import-untyped]
from sqlalchemy import create_engine, inspect, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from alembic import command
from app.core.config import get_settings
from app.core.timezones import ET
from app.models.credit_ledger import CreditLedgerEntry
from app.models.user import User
from app.services import credit_ledger, email_sender
from app.services.account_retention import run_account_retention
from app.services.auth_provider import AuthProviderError
from app.tasks import API_QUIET_BEAT_ENTRIES, celery_app
from app.tasks.account_retention_tasks import poll_account_retention_delivery


def _make_user(
    session: Session,
    *,
    created_at: datetime,
    email: str | None = None,
    delivery_email: str | None = None,
    email_verified_at: datetime | None = None,
    delivery_email_verified_at: datetime | None = None,
    subscription_status: str = "inactive",
    subscription_type: str | None = None,
    subscription_expires_on: date | None = None,
    cash_balance: Decimal = Decimal("0.00"),
    gift_balance: Decimal = Decimal("0.00"),
    deletion_warnings_sent: int = 0,
    deletion_warned_on: date | None = None,
    refund_notice_deadline: date | None = None,
    locale: str = "en",
) -> User:
    uid = uuid.uuid4()
    user = User(
        id=uid,
        auth_provider="supabase",
        auth_subject=f"sub-{uid}",
        email=email or f"{uid}@example.com",
        delivery_email=delivery_email,
        email_verified_at=email_verified_at,
        delivery_email_verified_at=delivery_email_verified_at,
        status="active",
        locale=locale,
        base_currency="USD",
        report_cadence="none",
        subscription_status=subscription_status,
        subscription_type=subscription_type,
        subscription_expires_on=subscription_expires_on,
        credit_cash_balance=cash_balance,
        credit_gift_balance=gift_balance,
        deletion_warnings_sent=deletion_warnings_sent,
        deletion_warned_on=deletion_warned_on,
        refund_notice_deadline=refund_notice_deadline,
        created_at=created_at,
    )
    session.add(user)
    session.commit()
    return user


def _add_paddle_purchase(
    session: Session,
    user: User,
    *,
    amount: Decimal,
    tx_id: str,
    created_at: datetime,
) -> CreditLedgerEntry:
    credit_ledger.record_purchase(
        session, user_id=user.id, credits=amount, transaction_id=tx_id, note="test purchase"
    )
    row = session.execute(
        select(CreditLedgerEntry).where(
            CreditLedgerEntry.idempotency_key == credit_ledger.purchase_key(tx_id)
        )
    ).scalar_one()
    row.created_at = created_at
    session.commit()
    session.refresh(user)
    return row


def test_01_day_135_nothing_day_136_warns_both_addresses(db_session: Session) -> None:
    """Acceptance 1: day 135 sends nothing; day 136 warns both addresses, verified or not."""
    signup = datetime(2026, 8, 28, 12, 0, tzinfo=ET)
    user = _make_user(
        db_session,
        created_at=signup,
        email="primary@example.com",
        delivery_email="backup@example.com",
        email_verified_at=signup,
        delivery_email_verified_at=None,
    )

    with (
        patch("app.services.account_retention.send_deletion_warning", return_value="msg-1") as warn,
        patch(
            "app.tasks.account_retention_tasks.poll_account_retention_delivery.apply_async"
        ) as poll,
    ):
        run_account_retention(db_session, now=datetime(2027, 1, 10, 11, 0, tzinfo=ET))
        assert warn.call_count == 0
        db_session.refresh(user)
        assert user.deletion_warnings_sent == 0
        assert user.deletion_warned_on is None

        run_account_retention(db_session, now=datetime(2027, 1, 11, 11, 0, tzinfo=ET))
        assert warn.call_count == 2
        recipients = [c.args[0] for c in warn.call_args_list]
        assert recipients == ["primary@example.com", "backup@example.com"]
        for c in warn.call_args_list:
            assert c.kwargs["warning_number"] == 1
            assert c.kwargs["deletion_date"] == date(2027, 2, 24)
        assert poll.call_count == 2
        db_session.refresh(user)
        assert user.deletion_warnings_sent == 1
        assert user.deletion_warned_on == date(2027, 1, 11)


def test_02_warning_intervals_and_deletion_schedule(db_session: Session) -> None:
    """Acceptance 2: warnings 2 & 3 follow 7d after previous, deletion 30d after 3rd; -1d does nothing."""
    signup = datetime(2026, 8, 28, 12, 0, tzinfo=ET)
    user = _make_user(db_session, created_at=signup, email_verified_at=signup)

    with (
        patch("app.services.account_retention.send_deletion_warning", return_value="msg-w") as warn,
        patch("app.services.account_retention.delete_auth_user") as del_auth,
        patch("app.tasks.account_retention_tasks.poll_account_retention_delivery.apply_async"),
    ):
        # Warning 1 on 2027-01-11
        run_account_retention(db_session, now=datetime(2027, 1, 11, 11, 0, tzinfo=ET))
        assert warn.call_count == 1
        assert warn.call_args.kwargs["deletion_date"] == date(2027, 2, 24)

        # Day +6 (2027-01-17): nothing
        run_account_retention(db_session, now=datetime(2027, 1, 17, 11, 0, tzinfo=ET))
        assert warn.call_count == 1

        # Day +7 (2027-01-18): warning 2
        run_account_retention(db_session, now=datetime(2027, 1, 18, 11, 0, tzinfo=ET))
        assert warn.call_count == 2
        assert warn.call_args.kwargs["warning_number"] == 2
        assert warn.call_args.kwargs["deletion_date"] == date(2027, 2, 24)

        # Day +6 (2027-01-24): nothing
        run_account_retention(db_session, now=datetime(2027, 1, 24, 11, 0, tzinfo=ET))
        assert warn.call_count == 2

        # Day +7 (2027-01-25): warning 3
        run_account_retention(db_session, now=datetime(2027, 1, 25, 11, 0, tzinfo=ET))
        assert warn.call_count == 3
        assert warn.call_args.kwargs["warning_number"] == 3
        assert warn.call_args.kwargs["deletion_date"] == date(2027, 2, 24)

        # Day +29 (2027-02-23): nothing
        run_account_retention(db_session, now=datetime(2027, 2, 23, 11, 0, tzinfo=ET))
        assert del_auth.call_count == 0
        assert db_session.get(User, user.id) is not None

        # Day +30 (2027-02-24): deleted
        run_account_retention(db_session, now=datetime(2027, 2, 24, 11, 0, tzinfo=ET))
        assert del_auth.call_count == 1
        assert db_session.get(User, user.id) is None


def test_03_start_date_uses_subscription_expiry_or_signup(db_session: Session) -> None:
    """Acceptance 3: start date is subscription_expires_on when present, otherwise signup."""
    old_signup = datetime(2026, 1, 1, 12, 0, tzinfo=ET)
    expired_user = _make_user(
        db_session,
        created_at=old_signup,
        email_verified_at=old_signup,
        subscription_status="expired",
        subscription_type="weekly",
        subscription_expires_on=date(2026, 8, 28),
    )

    with (
        patch("app.services.account_retention.send_deletion_warning", return_value="msg-s") as warn,
        patch("app.tasks.account_retention_tasks.poll_account_retention_delivery.apply_async"),
    ):
        # 135 days after 2026-08-28 is 2027-01-10 -> nothing even though signup was 1 year ago
        run_account_retention(db_session, now=datetime(2027, 1, 10, 11, 0, tzinfo=ET))
        assert warn.call_count == 0

        # 136 days after 2026-08-28 is 2027-01-11 -> warning 1
        run_account_retention(db_session, now=datetime(2027, 1, 11, 11, 0, tzinfo=ET))
        assert warn.call_count == 1
        db_session.refresh(expired_user)
        assert expired_user.deletion_warnings_sent == 1


def test_04_active_subscription_or_refundable_resets_non_refundable_does_not(
    db_session: Session,
) -> None:
    """Acceptance 4: active subscription or refundable cash resets count; non-refundable cash does not."""
    signup = datetime(2026, 6, 1, 12, 0, tzinfo=ET)
    now = datetime(2027, 1, 15, 11, 0, tzinfo=ET)

    sub_user = _make_user(
        db_session,
        created_at=signup,
        email_verified_at=signup,
        subscription_status="active",
        subscription_type="weekly",
        subscription_expires_on=date(2026, 8, 1),
        deletion_warnings_sent=2,
        deletion_warned_on=date(2027, 1, 1),
    )
    refundable_user = _make_user(
        db_session,
        created_at=signup,
        email_verified_at=signup,
        deletion_warnings_sent=2,
        deletion_warned_on=date(2027, 1, 1),
    )
    _add_paddle_purchase(
        db_session,
        refundable_user,
        amount=Decimal("10.00"),
        tx_id="tx-recent-987",
        created_at=now - timedelta(days=50),
    )
    non_refundable_user = _make_user(
        db_session,
        created_at=signup,
        email_verified_at=signup,
        deletion_warnings_sent=1,
        deletion_warned_on=date(2027, 1, 1),
    )
    _add_paddle_purchase(
        db_session,
        non_refundable_user,
        amount=Decimal("10.00"),
        tx_id="tx-old-987",
        created_at=now - timedelta(days=130),
    )

    with (
        patch("app.services.account_retention.send_deletion_warning", return_value="msg-r") as warn,
        patch("app.services.account_retention.send_refund_window_notice", return_value="msg-rf"),
        patch("app.tasks.account_retention_tasks.poll_account_retention_delivery.apply_async"),
    ):
        run_account_retention(db_session, now=now)

    db_session.refresh(sub_user)
    db_session.refresh(refundable_user)
    db_session.refresh(non_refundable_user)

    assert sub_user.deletion_warnings_sent == 0
    assert sub_user.deletion_warned_on is None
    assert refundable_user.deletion_warnings_sent == 0
    assert refundable_user.deletion_warned_on is None
    assert non_refundable_user.deletion_warnings_sent == 2
    assert non_refundable_user.deletion_warned_on == date(2027, 1, 15)
    assert warn.call_count == 1
    assert warn.call_args.args[0] == non_refundable_user.email


def test_05_failed_send_alerts_ops_unchanged_retries_next_run(db_session: Session) -> None:
    """Acceptance 5: failed send alerts Ops, leaves count unchanged, retries next run and shifts later dates."""
    signup = datetime(2026, 8, 28, 12, 0, tzinfo=ET)
    user = _make_user(
        db_session,
        created_at=signup,
        email_verified_at=signup,
        deletion_warnings_sent=1,
        deletion_warned_on=date(2027, 1, 11),
    )

    with (
        patch("app.services.account_retention.send_deletion_warning", return_value=None) as warn,
        patch("app.services.account_retention.send_ops_alert") as ops,
        patch("app.tasks.account_retention_tasks.poll_account_retention_delivery.apply_async"),
    ):
        run_account_retention(db_session, now=datetime(2027, 1, 18, 11, 0, tzinfo=ET))
        assert warn.call_count == 1
        assert ops.call_count == 1
        db_session.refresh(user)
        assert user.deletion_warnings_sent == 1
        assert user.deletion_warned_on == date(2027, 1, 11)

    with (
        patch(
            "app.services.account_retention.send_deletion_warning", return_value="msg-ok"
        ) as warn,
        patch("app.tasks.account_retention_tasks.poll_account_retention_delivery.apply_async"),
    ):
        # Next day (2027-01-19): succeeds
        run_account_retention(db_session, now=datetime(2027, 1, 19, 11, 0, tzinfo=ET))
        assert warn.call_count == 1
        assert warn.call_args.kwargs["warning_number"] == 2
        assert warn.call_args.kwargs["deletion_date"] == date(2027, 2, 25)
        db_session.refresh(user)
        assert user.deletion_warnings_sent == 2
        assert user.deletion_warned_on == date(2027, 1, 19)

        # 2027-01-25 (6 days later): too early
        run_account_retention(db_session, now=datetime(2027, 1, 25, 11, 0, tzinfo=ET))
        assert warn.call_count == 1

        # 2027-01-26 (7 days later): warning 3
        run_account_retention(db_session, now=datetime(2027, 1, 26, 11, 0, tzinfo=ET))
        assert warn.call_count == 2
        assert warn.call_args.kwargs["warning_number"] == 3
        assert warn.call_args.kwargs["deletion_date"] == date(2027, 2, 25)


def test_06_unverified_gets_verification_email_verified_does_not(db_session: Session) -> None:
    """Acceptance 6: unverified account gets verification email and note; verified does not."""
    signup = datetime(2026, 8, 28, 12, 0, tzinfo=ET)
    unverified_user = _make_user(db_session, created_at=signup, email_verified_at=None)
    verified_user = _make_user(db_session, created_at=signup, email_verified_at=signup)

    with (
        patch("app.services.account_retention.send_deletion_warning", return_value="msg-v") as warn,
        patch("app.services.account_retention.create_verification") as create_ver,
        patch("app.tasks.account_retention_tasks.poll_account_retention_delivery.apply_async"),
    ):
        run_account_retention(db_session, now=datetime(2027, 1, 11, 11, 0, tzinfo=ET))

    by_email = {c.args[0]: c.kwargs for c in warn.call_args_list}
    assert by_email[unverified_user.email]["unverified"] is True
    assert by_email[verified_user.email]["unverified"] is False
    assert create_ver.call_count == 1
    assert create_ver.call_args.kwargs == {
        "email": unverified_user.email,
        "purpose": "account_email",
        "user_id": unverified_user.id,
    }

    # Verify email renderer includes/omits verification clause based on unverified flag.
    with patch("app.services.email_sender.httpx.Client") as client:
        post = client.return_value.__enter__.return_value.post
        post.return_value.json.return_value = {"id": "msg-render"}
        email_sender.send_deletion_warning(
            "u@example.com",
            locale="en",
            warning_number=1,
            deletion_date=date(2027, 2, 24),
            cash_balance=Decimal("0.00"),
            gift_balance=Decimal("5.00"),
            unverified=True,
        )
        unverified_text = post.call_args.kwargs["json"]["text"]
        email_sender.send_deletion_warning(
            "v@example.com",
            locale="en",
            warning_number=1,
            deletion_date=date(2027, 2, 24),
            cash_balance=Decimal("0.00"),
            gift_balance=Decimal("5.00"),
            unverified=False,
        )
        verified_text = post.call_args.kwargs["json"]["text"]
    unverified_clause = email_sender._ACCOUNT_RETENTION_COPY["en"]["warning_unverified"]
    assert unverified_clause in unverified_text
    assert unverified_clause not in verified_text


@pytest.mark.parametrize(
    ("initial_cash", "expected_relinquish"),
    [(Decimal("3.50"), Decimal("-3.50")), (Decimal("-2.00"), Decimal("2.00"))],
)
def test_07_deletion_positive_and_negative_cash_balances(
    db_session: Session, initial_cash: Decimal, expected_relinquish: Decimal
) -> None:
    """Acceptance 7: deletion zeroes +3.50 with -3.50 and -2.00 with +2.00; user gone, ledger kept."""
    signup = datetime(2026, 6, 1, 12, 0, tzinfo=ET)
    user = _make_user(
        db_session,
        created_at=signup,
        email_verified_at=signup,
        cash_balance=initial_cash,
        gift_balance=Decimal("5.00"),
        deletion_warnings_sent=3,
        deletion_warned_on=date(2027, 1, 25),
    )
    uid = user.id
    earlier = CreditLedgerEntry(
        user_id=uid,
        bucket="gift",
        amount=Decimal("5.00"),
        balance_after=Decimal("5.00"),
        reason="signup_grant",
        actor_type="system",
        idempotency_key=f"signup_grant:test-{uid}",
    )
    db_session.add(earlier)
    db_session.commit()
    earlier_id = earlier.id

    with patch("app.services.account_retention.delete_auth_user") as del_auth:
        run_account_retention(db_session, now=datetime(2027, 2, 24, 11, 0, tzinfo=ET))

    assert del_auth.call_count == 1
    assert db_session.get(User, uid) is None
    rows = list(
        db_session.scalars(
            select(CreditLedgerEntry)
            .where(CreditLedgerEntry.user_id == uid)
            .order_by(CreditLedgerEntry.id)
        )
    )
    assert len(rows) == 2
    assert rows[0].id == earlier_id
    assert rows[0].user_deleted_at is not None
    entry = rows[1]
    assert entry.reason == "relinquish"
    assert entry.actor_type == "system"
    assert entry.bucket == "cash"
    assert entry.amount == expected_relinquish
    assert entry.balance_after == Decimal("0.00")
    assert entry.idempotency_key == f"relinquish:{uid}"
    assert entry.user_deleted_at is not None


def test_08_subscribed_after_third_warning_not_deleted(db_session: Session) -> None:
    """Acceptance 8: an account that subscribes after the third warning is not deleted."""
    signup = datetime(2026, 6, 1, 12, 0, tzinfo=ET)
    user = _make_user(
        db_session,
        created_at=signup,
        email_verified_at=signup,
        subscription_status="active",
        subscription_type="weekly",
        subscription_expires_on=date(2026, 8, 1),
        deletion_warnings_sent=3,
        deletion_warned_on=date(2027, 1, 25),
    )

    with patch("app.services.account_retention.delete_auth_user") as del_auth:
        run_account_retention(db_session, now=datetime(2027, 2, 24, 11, 0, tzinfo=ET))

    assert del_auth.call_count == 0
    db_session.refresh(user)
    assert db_session.get(User, user.id) is not None
    assert user.deletion_warnings_sent == 0
    assert user.deletion_warned_on is None


def test_09_auth_failure_during_deletion_keeps_local_rows_and_alerts_ops(
    db_session: Session,
) -> None:
    """Acceptance 9: Auth failure rolls back local rows and alerts Ops."""
    signup = datetime(2026, 6, 1, 12, 0, tzinfo=ET)
    user = _make_user(
        db_session,
        created_at=signup,
        email_verified_at=signup,
        cash_balance=Decimal("4.00"),
        deletion_warnings_sent=3,
        deletion_warned_on=date(2027, 1, 25),
    )
    uid = user.id

    with (
        patch(
            "app.services.account_retention.delete_auth_user",
            side_effect=AuthProviderError("supabase down"),
        ),
        patch("app.services.account_retention.send_ops_alert") as ops,
    ):
        run_account_retention(db_session, now=datetime(2027, 2, 24, 11, 0, tzinfo=ET))

    assert ops.call_count == 1
    persisted = db_session.get(User, uid)
    assert persisted is not None
    assert persisted.credit_cash_balance == Decimal("4.00")
    assert (
        db_session.scalars(select(CreditLedgerEntry).where(CreditLedgerEntry.user_id == uid)).all()
        == []
    )


def test_10_refund_window_notice_timing_once_per_purchase_non_subscribers(
    db_session: Session,
) -> None:
    """Acceptance 10: refund-window notice fires once from 30d before closing, not at 31d or to subscribers."""
    purchase_dt = datetime(2026, 10, 1, 14, 0, tzinfo=ET)
    # closing date = 2026-10-01 + 120d = 2027-01-29
    closing_date = date(2027, 1, 29)
    purchase2_dt = datetime(2026, 10, 6, 14, 0, tzinfo=ET)
    # closing date = 2026-10-06 + 120d = 2027-02-03
    closing_date2 = date(2027, 2, 3)

    unsub = _make_user(db_session, created_at=purchase_dt, email_verified_at=purchase_dt)
    _add_paddle_purchase(
        db_session, unsub, amount=Decimal("10.00"), tx_id="tx-unsub-987", created_at=purchase_dt
    )
    _add_paddle_purchase(
        db_session, unsub, amount=Decimal("10.00"), tx_id="tx-unsub2-987", created_at=purchase2_dt
    )

    sub = _make_user(
        db_session,
        created_at=purchase_dt,
        email_verified_at=purchase_dt,
        subscription_status="active",
        subscription_type="weekly",
        subscription_expires_on=date(2027, 2, 1),
    )
    _add_paddle_purchase(
        db_session, sub, amount=Decimal("10.00"), tx_id="tx-sub-987", created_at=purchase_dt
    )

    with (
        patch(
            "app.services.account_retention.send_refund_window_notice", return_value="msg-rf"
        ) as notice,
        patch("app.tasks.account_retention_tasks.poll_account_retention_delivery.apply_async"),
    ):
        # 31 days before first closing (2026-12-29): nothing
        run_account_retention(db_session, now=datetime(2026, 12, 29, 11, 0, tzinfo=ET))
        assert notice.call_count == 0

        # 30 days before first closing (2026-12-30): sent to unsub only, listing first purchase only
        run_account_retention(db_session, now=datetime(2026, 12, 30, 11, 0, tzinfo=ET))
        assert notice.call_count == 1
        assert notice.call_args.args[0] == unsub.email
        assert notice.call_args.kwargs["purchases"] == [(date(2026, 10, 1), closing_date)]
        db_session.refresh(unsub)
        assert unsub.refund_notice_deadline == closing_date

        # Next day (2026-12-31) and 31 days before second closing (2027-01-03): not sent again
        run_account_retention(db_session, now=datetime(2026, 12, 31, 11, 0, tzinfo=ET))
        run_account_retention(db_session, now=datetime(2027, 1, 3, 11, 0, tzinfo=ET))
        assert notice.call_count == 1

        # 30 days before second closing (2027-01-04): sent with only the second purchase
        run_account_retention(db_session, now=datetime(2027, 1, 4, 11, 0, tzinfo=ET))
        assert notice.call_count == 2
        assert notice.call_args.args[0] == unsub.email
        assert notice.call_args.kwargs["purchases"] == [(date(2026, 10, 6), closing_date2)]
        db_session.refresh(unsub)
        assert unsub.refund_notice_deadline == closing_date2


def test_11_bounce_poll_alerts_ops_and_leaves_count_unchanged(db_session: Session) -> None:
    """Acceptance 11: bounced retention email alerts Ops and leaves warning count unchanged."""
    signup = datetime(2026, 8, 28, 12, 0, tzinfo=ET)
    user = _make_user(
        db_session,
        created_at=signup,
        email_verified_at=signup,
        deletion_warnings_sent=1,
        deletion_warned_on=date(2027, 1, 11),
    )

    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.json.return_value = {"last_event": "bounced"}
    mock_resp.raise_for_status.return_value = None

    with (
        patch("app.tasks.account_retention_tasks.get_settings") as mock_settings,
        patch("app.tasks.account_retention_tasks.httpx.Client") as mock_client,
        patch("app.tasks.account_retention_tasks.send_ops_alert") as ops,
    ):
        mock_settings.return_value.RESEND_ALL_ACCESS_API_KEY.get_secret_value.return_value = "k"
        mock_client.return_value.__enter__.return_value.get.return_value = mock_resp
        result = poll_account_retention_delivery("msg-bounce-1", str(user.id), "deletion_warning")

    assert result == "undeliverable_bounced"
    assert ops.call_count == 1
    body = ops.call_args.kwargs.get(
        "body", ops.call_args.args[1] if len(ops.call_args.args) > 1 else ""
    )
    assert str(user.id) in body
    assert "deletion_warning" in body
    assert "bounced" in body
    db_session.refresh(user)
    assert user.deletion_warnings_sent == 1
    assert user.deletion_warned_on == date(2027, 1, 11)


def test_12_beat_schedule_and_migration(alembic_cfg: Config) -> None:
    """Beat entry registered at 11:00 ET with API_QUIET_BEAT_ENTRIES=False; migration up/down clean."""
    entry = celery_app.conf.beat_schedule["account-retention-daily"]
    assert entry["task"] == "app.tasks.account_retention_tasks.run_account_retention"
    assert entry["schedule"] == crontab(hour=11, minute=0)
    assert API_QUIET_BEAT_ENTRIES["account-retention-daily"] is False

    command.upgrade(alembic_cfg, "k97900000001")
    engine = create_engine(get_settings().database_url)
    try:
        cols_before = {c["name"] for c in inspect(engine).get_columns("users")}
        assert "deletion_warnings_sent" not in cols_before

        command.upgrade(alembic_cfg, "k98700000001")
        cols_after = {c["name"] for c in inspect(engine).get_columns("users")}
        assert {
            "deletion_warnings_sent",
            "deletion_warned_on",
            "refund_notice_deadline",
        }.issubset(cols_after)

        # CHECK constraint rejects values outside 0..3
        uid = uuid.uuid4()
        with pytest.raises(IntegrityError), engine.begin() as conn:
            conn.execute(
                text(
                    "INSERT INTO users (id, auth_provider, email, status, locale, base_currency, "
                    "report_cadence, deletion_warnings_sent) "
                    "VALUES (:id, 'supabase', 'chk@example.com', 'active', 'en', 'USD', 'none', 4)"
                ),
                {"id": uid},
            )

        command.downgrade(alembic_cfg, "k97900000001")
        cols_down = {c["name"] for c in inspect(engine).get_columns("users")}
        assert "deletion_warnings_sent" not in cols_down
        assert "deletion_warned_on" not in cols_down
        assert "refund_notice_deadline" not in cols_down
    finally:
        engine.dispose()
