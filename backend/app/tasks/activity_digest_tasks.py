"""Daily 08:00 ET visitor activity and Web signup conversion email (#973)."""

from __future__ import annotations

from datetime import datetime

from app.services.activity_digest import build_daily_activity_digest, render_daily_activity_digest
from app.services.email_sender import send_ops_alert as send_ops_alert
from app.tasks import celery_app


@celery_app.task(  # type: ignore[untyped-decorator]
    name="app.tasks.activity_digest_tasks.send_daily_activity_digest",
)
def send_daily_activity_digest(*, anchor_iso: str | None = None) -> str:
    from app.core.database import SessionLocal

    anchor = datetime.fromisoformat(anchor_iso) if anchor_iso else None
    with SessionLocal() as session:
        digest = build_daily_activity_digest(session, anchor=anchor)
    subject, body = render_daily_activity_digest(digest)
    send_ops_alert(
        subject,
        body,
        idempotency_key=f"daily-activity-digest:{digest.anchor_et.date().isoformat()}",
        severity="INFO",
    )
    return "sent"
