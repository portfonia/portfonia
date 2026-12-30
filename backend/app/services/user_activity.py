"""Best-effort activity recording in the caller's transaction."""

import logging
import re
from datetime import datetime
from uuid import UUID

from fastapi import Request
from sqlalchemy.orm import Session

from app.core.timezones import ET
from app.models.user_activity import UserActivity

logger = logging.getLogger(__name__)

_VISITOR_ID_RE = re.compile(r"^[A-Za-z0-9_-]{16,64}$")


def visitor_detail(request: Request | None) -> dict[str, object]:
    raw = request.headers.get("x-portfonia-visitor-id") if request is not None else None
    val = raw.strip() if raw else ""
    return {"visitor_id": val} if _VISITOR_ID_RE.fullmatch(val) else {}


def record(
    session: Session,
    user_id: UUID | None,
    event: str,
    detail: dict[str, object] | None = None,
    request: Request | None = None,
) -> None:
    try:
        user_agent = request.headers.get("user-agent") if request is not None else None
        session.add(
            UserActivity(
                occurred_at=datetime.now(tz=ET),
                user_id=user_id,
                event=event,
                detail=detail if detail is not None else {},
                client_ip=request.client.host if request is not None and request.client else None,
                user_agent=user_agent[:512].replace("\x00", "\ufffd")
                if user_agent is not None
                else None,
            )
        )
    except Exception:
        logger.error("Account activity recording failed")
