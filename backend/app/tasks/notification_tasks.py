"""Explicit, user-triggered notification emails (issue #202).

Distinct from report_tasks.py: nothing here is a scheduled/formal report —
no `reports` row, no `user_watermark()`/period_start/period_end. Each task
is dispatched from a user clicking a button, not from Beat or a report
fan-out.
"""

from __future__ import annotations

import logging
from typing import Any
from uuid import UUID

from celery import Task  # type: ignore[import-untyped]

from app.services.email_sender import send_api_access_notice, send_portfolio_overview_email
from app.tasks import celery_app

logger = logging.getLogger(__name__)


@celery_app.task(  # type: ignore[untyped-decorator]
    name="app.tasks.notification_tasks.send_portfolio_overview_email_task",
    bind=True,
    max_retries=0,
)
def send_portfolio_overview_email_task(self: Any, user_id: str, base_currency: str) -> None:
    """Fire-and-forget send for POST /portfolio/send-overview.

    No retry: the router has already claimed the 15-minute cooldown slot
    before dispatching this (issue #202) — retrying a failed send here
    would either burn that claim on a delivery that never happened, or
    (if retried past the cooldown window) violate the very rate limit the
    endpoint just enforced. A failed send is visible via the ops alerts
    `send_portfolio_overview_email` already fires on an unresolved
    recipient, and via Resend's own dashboard for a transport failure.
    """
    from app.core.database import SessionLocal

    session = SessionLocal()
    try:
        send_portfolio_overview_email(session, UUID(user_id), base_currency)
    finally:
        session.close()


@celery_app.task(  # type: ignore[untyped-decorator]
    name="app.tasks.notification_tasks.send_api_access_notice_task", bind=True, max_retries=1
)
def send_api_access_notice_task(self: Any, user_id: str) -> None:
    """Resolve a verified address and send one claimed ET-day access notice."""
    from app.core.database import SessionLocal
    from app.models.user import User
    from app.services.api_token_revoke_link import create_link
    from app.services.user_directory import notice_recipient_with_purpose

    with SessionLocal() as session:
        uid = UUID(user_id)
        recipient = notice_recipient_with_purpose(session, uid)
        if recipient is None:
            logger.info("API access notice skipped: no verified recipient user_id=%s", uid)
            return
        user = session.get(User, uid)
        assert user is not None
        revoke_url = f"https://portfonia.com/agent/revoke?t={create_link(uid)}"
        if not send_api_access_notice(recipient[0], revoke_url, locale=user.locale):
            if self.request.retries < self.max_retries:
                raise self.retry(countdown=300)
            logger.error("API access notice delivery failed after retry user_id=%s", uid)


@celery_app.task(  # type: ignore[untyped-decorator]
    name="app.tasks.notification_tasks.send_api_modification_notice_task", bind=True, max_retries=1
)
def send_api_modification_notice_task(self: Any, user_id: str) -> None:
    """One independently claimed modification notice with the existing retry policy."""
    from app.core.database import SessionLocal
    from app.models.user import User
    from app.services.api_token_revoke_link import create_link
    from app.services.email_sender import send_api_modification_notice
    from app.services.user_directory import notice_recipient_with_purpose

    with SessionLocal() as session:
        uid = UUID(user_id)
        recipient = notice_recipient_with_purpose(session, uid)
        if recipient is None:
            logger.info("API modification notice skipped: no verified recipient user_id=%s", uid)
            return
        user = session.get(User, uid)
        assert user is not None
        revoke_url = f"https://portfonia.com/agent/revoke?t={create_link(uid)}"
        if not send_api_modification_notice(recipient[0], revoke_url, locale=user.locale):
            if self.request.retries < self.max_retries:
                raise self.retry(countdown=300)
            logger.error("API modification notice delivery failed after retry user_id=%s", uid)


@celery_app.task(  # type: ignore[untyped-decorator]
    name="app.tasks.notification_tasks.send_email_recipient_notice_task", bind=True, max_retries=1
)
def send_email_recipient_notice_task(
    self: Any, user_id: str, new_recipient: str, changed_at_et: str
) -> None:
    """Send receiving-address change notice to the verified account address (#979)."""
    from app.core.database import SessionLocal
    from app.models.user import User
    from app.services.api_token_revoke_link import create_link
    from app.services.email_sender import send_email_recipient_notice

    with SessionLocal() as session:
        uid = UUID(user_id)
        user = session.get(User, uid)
        if user is None or user.status != "active" or user.email_verified_at is None:
            logger.info("Email recipient notice skipped: account not verified user_id=%s", uid)
            return
        revoke_url = f"https://portfonia.com/agent/revoke?t={create_link(uid)}"
        if not send_email_recipient_notice(
            user.email,
            new_recipient=new_recipient,
            changed_at_et=changed_at_et,
            revoke_url=revoke_url,
            locale=user.locale,
        ):
            if self.request.retries < self.max_retries:
                raise self.retry(countdown=300)
            logger.error("Email recipient notice delivery failed after retry user_id=%s", uid)


@celery_app.task(  # type: ignore[untyped-decorator]
    name="app.tasks.notification_tasks.send_account_email_changed_notice_task",
    bind=True,
    max_retries=1,
)
def send_account_email_changed_notice_task(
    self: Any, user_id: str, old_email: str, changed_at_et: str
) -> None:
    """Send account-email-changed notice to the former verified address (#999)."""
    from app.core.database import SessionLocal
    from app.models.user import User
    from app.services.email_sender import send_account_email_changed_notice

    with SessionLocal() as session:
        uid = UUID(user_id)
        user = session.get(User, uid)
        locale = user.locale if user is not None else "en"
        if not send_account_email_changed_notice(
            old_email,
            changed_at_et=changed_at_et,
            locale=locale,
        ):
            if self.request.retries < self.max_retries:
                raise self.retry(countdown=300)
            logger.error("Account email changed notice delivery failed after retry user_id=%s", uid)


@celery_app.task(  # type: ignore[untyped-decorator]
    name="app.tasks.notification_tasks.send_holdings_change_alert_task", bind=True, max_retries=1
)
def send_holdings_change_alert_task(
    self: Task, user_id: str, group_id: str, claimed: bool = False
) -> None:
    """Evaluate one consistent reconstruction snapshot and retry delivery once."""
    from app.core.database import SessionLocal
    from app.services.holding_change_alerts import evaluate_change_alert

    try:
        with SessionLocal() as session:
            session.connection(execution_options={"isolation_level": "REPEATABLE READ"})
            delivered = evaluate_change_alert(
                session, UUID(user_id), UUID(group_id), claimed=claimed
            )
    except Exception:
        logger.error("Holdings change alert evaluation failed user_id=%s", user_id)
        return
    if not delivered:
        if self.request.retries < self.max_retries:
            raise self.retry(kwargs={"claimed": True}, countdown=300)
        logger.error("Holdings change alert delivery failed after retry user_id=%s", user_id)


@celery_app.task(  # type: ignore[untyped-decorator]
    name="app.tasks.notification_tasks.send_news_flash_retry_task", bind=True, max_retries=0
)
def send_news_flash_retry_task(
    self: Task, user_id: str, collection_run_id: str, link_ids: list[str]
) -> None:
    """Single 300s retry for a failed Jade News Flash delivery (#970)."""
    from app.core.database import SessionLocal
    from app.services.news_flash import retry_news_flash

    try:
        with SessionLocal() as session:
            retry_news_flash(
                session,
                UUID(user_id),
                UUID(collection_run_id),
                [UUID(lid) for lid in link_ids],
            )
    except Exception as exc:
        logger.error("News Flash retry failed user_id=%s: %s", user_id, type(exc).__name__)
