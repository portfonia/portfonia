"""Celery tasks for account retention and bounce polling (#987)."""

from __future__ import annotations

import logging
from typing import Any

import httpx

from app.core.config import get_settings
from app.services.email_sender import send_ops_alert
from app.tasks import celery_app
from app.tasks.email_verification_tasks import (
    RESEND_EMAIL_URL,
    UNDELIVERABLE_EVENTS,
    alert_resend_all_access_key_issue,
)

logger = logging.getLogger(__name__)


@celery_app.task(name="app.tasks.account_retention_tasks.run_account_retention")  # type: ignore[untyped-decorator]
def run_account_retention() -> dict[str, int]:
    """Daily Beat job for account retention warnings, deletion and refund-window notices."""
    from app.core.database import SessionLocal
    from app.services.account_retention import run_account_retention as run_service

    session = SessionLocal()
    try:
        return run_service(session)
    finally:
        session.close()


@celery_app.task(  # type: ignore[untyped-decorator]
    name="app.tasks.account_retention_tasks.poll_account_retention_delivery",
    bind=True,
    max_retries=3,
    default_retry_delay=120,
)
def poll_account_retention_delivery(
    self: Any, provider_message_id: str, user_id: str, kind: str
) -> str:
    """Poll Resend 10 minutes after a retention email; alert Ops on bounce/complaint only."""
    settings = get_settings()
    if settings.RESEND_ALL_ACCESS_API_KEY is None:
        logger.info("account retention delivery poll skipped: RESEND_ALL_ACCESS_API_KEY unset")
        alert_resend_all_access_key_issue("missing")
        return "skipped_no_key"

    api_key = settings.RESEND_ALL_ACCESS_API_KEY.get_secret_value()
    try:
        with httpx.Client(timeout=15.0) as client:
            resp = client.get(
                RESEND_EMAIL_URL.format(id=provider_message_id),
                headers={"Authorization": f"Bearer {api_key}"},
            )
        if resp.status_code == 404:
            return "skipped_not_found_at_provider"
        if resp.status_code == 401:
            logger.error(
                "account retention delivery poll: RESEND_ALL_ACCESS_API_KEY unauthorized (401)"
            )
            alert_resend_all_access_key_issue("unauthorized")
            return "skipped_unauthorized"
        resp.raise_for_status()
        last_event = resp.json().get("last_event")
        if last_event in UNDELIVERABLE_EVENTS:
            send_ops_alert(
                subject=f"Portfonia ops: {kind} email {last_event}",
                body=(
                    f"user_id={user_id} kind={kind} event={last_event} "
                    f"provider_message_id={provider_message_id}"
                ),
                severity="WARNING",
            )
            return f"undeliverable_{last_event}"
        return f"ok_{last_event}"
    except httpx.HTTPError as exc:
        logger.exception(
            "account retention delivery poll failed for user %s (%s)", user_id, provider_message_id
        )
        raise self.retry() from exc
