"""Daily account retention job: deletion warnings, 180-day closure and refund-window notices (#987)."""

from __future__ import annotations

import logging
import uuid
from datetime import date, datetime, timedelta

from sqlalchemy import and_, or_, select
from sqlalchemy.orm import Session

from app.core.timezones import ET, today_et
from app.models.credit_ledger import CreditLedgerEntry
from app.models.user import User
from app.services import credit_ledger, subscription
from app.services.auth_provider import AuthProviderError, delete_auth_user
from app.services.email_sender import (
    send_deletion_warning,
    send_ops_alert,
    send_refund_window_notice,
)
from app.services.email_verification import create_verification
from app.services.invites import _normalize_email
from app.services.user_purge import purge_user

logger = logging.getLogger(__name__)

_WARNING_START_DAYS = 136
_WARNING_INTERVAL_DAYS = 7
_DELETION_AFTER_THIRD_DAYS = 30
_REFUND_WINDOW_DAYS = 120
_REFUND_NOTICE_LEAD_DAYS = 30
_PLANNED_DELETION_OFFSET = {1: 44, 2: 37, 3: 30}
_PLAN_ORDER: tuple[str, ...] = ("weekly", "mwf", "daily", "jade")


def _recipients(user: User) -> list[str]:
    addresses = [user.email]
    if user.delivery_email:
        backup = user.delivery_email.strip()
        if backup and _normalize_email(backup) != _normalize_email(user.email):
            addresses.append(backup)
    return addresses


def _start_date(user: User) -> date:
    if user.subscription_expires_on is not None:
        return user.subscription_expires_on
    return user.created_at.astimezone(ET).date()


def _schedule_bounce_poll(provider_message_id: str, user_id: uuid.UUID, kind: str) -> None:
    from app.tasks.account_retention_tasks import poll_account_retention_delivery
    from app.tasks.email_verification_tasks import POLL_DELAY_SECONDS

    try:
        poll_account_retention_delivery.apply_async(
            args=[provider_message_id, str(user_id), kind],
            countdown=POLL_DELAY_SECONDS,
        )
    except Exception:
        logger.exception(
            "account retention: failed to schedule bounce poll for user %s (%s)", user_id, kind
        )


def _due_purchases(session: Session, user: User, today: date) -> list[tuple[date, date]]:
    rows = session.scalars(
        select(CreditLedgerEntry).where(
            CreditLedgerEntry.user_id == user.id,
            CreditLedgerEntry.bucket == "cash",
            CreditLedgerEntry.reason == "recharge",
            CreditLedgerEntry.idempotency_key.startswith("recharge:paddle:"),
        )
    ).all()
    latest_closing = today + timedelta(days=_REFUND_NOTICE_LEAD_DAYS)
    due: list[tuple[date, date]] = []
    for entry in rows:
        tx_id = entry.idempotency_key.removeprefix("recharge:paddle:")
        _, remainder = credit_ledger.purchase_refundable(session, tx_id)
        if remainder <= 0:
            continue
        closing_date = (
            (entry.created_at + timedelta(days=_REFUND_WINDOW_DAYS)).astimezone(ET).date()
        )
        if not (today <= closing_date <= latest_closing):
            continue
        if user.refund_notice_deadline is not None and closing_date <= user.refund_notice_deadline:
            continue
        due.append((entry.created_at.astimezone(ET).date(), closing_date))
    due.sort(key=lambda item: (item[1], item[0]))
    return due


def _send_refund_notice_if_due(session: Session, user: User, today: date) -> bool:
    due = _due_purchases(session, user, today)
    if not due:
        return False
    fees = {plan: subscription.plan_fee(user, plan) for plan in _PLAN_ORDER}
    all_ok = True
    for addr in _recipients(user):
        msg_id = send_refund_window_notice(
            addr,
            locale=user.locale,
            purchases=due,
            cash_balance=user.credit_cash_balance,
            gift_balance=user.credit_gift_balance,
            plan_fees=fees,
        )
        if msg_id is None:
            all_ok = False
        else:
            _schedule_bounce_poll(msg_id, user.id, "refund_window_notice")
    if not all_ok:
        send_ops_alert(
            "Portfonia ops: refund-window notice failed",
            f"user_id={user.id} due_count={len(due)}",
        )
        return False
    user.refund_notice_deadline = max(closing for _, closing in due)
    session.commit()
    return True


def _send_next_warning(session: Session, user: User, today: date) -> bool:
    next_warning = user.deletion_warnings_sent + 1
    deletion_date = today + timedelta(days=_PLANNED_DELETION_OFFSET[next_warning])
    unverified = user.email_verified_at is None
    all_ok = True
    for addr in _recipients(user):
        msg_id = send_deletion_warning(
            addr,
            locale=user.locale,
            warning_number=next_warning,
            deletion_date=deletion_date,
            cash_balance=user.credit_cash_balance,
            gift_balance=user.credit_gift_balance,
            unverified=unverified,
        )
        if msg_id is None:
            all_ok = False
        else:
            _schedule_bounce_poll(msg_id, user.id, "deletion_warning")
    if not all_ok:
        send_ops_alert(
            "Portfonia ops: deletion warning email failed",
            f"user_id={user.id} warning={next_warning}",
        )
        return False

    user.deletion_warnings_sent = next_warning
    user.deletion_warned_on = today
    session.commit()

    if unverified:
        try:
            create_verification(
                session,
                email=user.email,
                purpose="account_email",
                user_id=user.id,
            )
        except Exception as exc:
            session.rollback()
            logger.exception(
                "account retention: verification email failed after warning %d for user %s",
                next_warning,
                user.id,
            )
            send_ops_alert(
                "Portfonia ops: retention verification email failed",
                f"user_id={user.id} warning={next_warning} error={type(exc).__name__}: {exc}",
            )
    return True


def _delete_for_retention(session: Session, user_id: uuid.UUID, today: date, now: datetime) -> bool:
    try:
        user = credit_ledger._lock_user(session, user_id)
    except LookupError:
        return False

    subscribed = user.subscription_status == "active"
    day = (today - _start_date(user)).days
    held = credit_ledger.refundable_cash(session, user.id, now) > 0
    if (
        user.status != "active"
        or subscribed
        or day < _WARNING_START_DAYS
        or held
        or user.deletion_warnings_sent != 3
        or user.deletion_warned_on is None
        or (today - user.deletion_warned_on).days < _DELETION_AFTER_THIRD_DAYS
    ):
        session.rollback()
        return False

    auth_subject = user.auth_subject
    if user.credit_cash_balance != 0:
        credit_ledger.relinquish_cash_on_closure(session, user)
        session.flush()
    purge_user(session, user_id)
    session.flush()
    if auth_subject is not None:
        try:
            delete_auth_user(auth_subject)
        except AuthProviderError as exc:
            session.rollback()
            logger.error("account retention: Auth deletion failed for user_id=%s: %s", user_id, exc)
            send_ops_alert(
                "Portfonia ops: account retention Auth deletion failed",
                f"user_id={user_id} error={exc}",
            )
            return False
    try:
        session.commit()
    except Exception:
        session.rollback()
        logger.error("account retention deletion commit failed; user_id=%s", user_id)
        if auth_subject is not None:
            send_ops_alert(
                "Portfonia ops: account retention deletion commit failed after Auth delete",
                str(user_id),
            )
        return False
    return True


def _process_user(session: Session, user_id: uuid.UUID, today: date, now: datetime) -> str:
    user = session.get(User, user_id)
    if user is None or user.status != "active":
        return "skipped"

    subscribed = user.subscription_status == "active"
    day = (today - _start_date(user)).days
    held = credit_ledger.refundable_cash(session, user.id, now) > 0

    outcome = "noop"
    if subscribed or day < _WARNING_START_DAYS or held:
        if user.deletion_warnings_sent != 0 or user.deletion_warned_on is not None:
            user.deletion_warnings_sent = 0
            user.deletion_warned_on = None
            session.commit()
            outcome = "reset"
        if not subscribed and held and _send_refund_notice_if_due(session, user, today):
            return "refund_noticed"
        return outcome

    if user.deletion_warnings_sent == 0 or (
        user.deletion_warnings_sent in (1, 2)
        and user.deletion_warned_on is not None
        and (today - user.deletion_warned_on).days >= _WARNING_INTERVAL_DAYS
    ):
        return "warned" if _send_next_warning(session, user, today) else "failed"

    if (
        user.deletion_warnings_sent == 3
        and user.deletion_warned_on is not None
        and (today - user.deletion_warned_on).days >= _DELETION_AFTER_THIRD_DAYS
    ):
        return "deleted" if _delete_for_retention(session, user.id, today, now) else "noop"

    return "noop"


def run_account_retention(session: Session, *, now: datetime | None = None) -> dict[str, int]:
    """Run the daily account-retention pass, committing one user at a time."""
    if now is None:
        today = today_et()
        now = datetime.now(ET)
    else:
        now = now.astimezone(ET)
        today = now.date()

    user_ids = list(
        session.scalars(
            select(User.id)
            .where(
                or_(
                    and_(User.status == "active", User.subscription_status != "active"),
                    User.deletion_warnings_sent > 0,
                )
            )
            .order_by(User.id)
        ).all()
    )
    counts: dict[str, int] = {
        "warned": 0,
        "deleted": 0,
        "refund_noticed": 0,
        "reset": 0,
        "failed": 0,
    }
    for uid in user_ids:
        try:
            outcome = _process_user(session, uid, today, now)
            if outcome in counts:
                counts[outcome] += 1
        except Exception:
            session.rollback()
            logger.exception("account retention failed for user %s", uid)
            counts["failed"] += 1
    return counts
