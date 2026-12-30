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

VISITOR_ID_HEADER = "x-portfonia-visitor-id"
_VISITOR_ID_RE = re.compile(r"^[A-Za-z0-9_-]{16,64}$")


def normalize_visitor_id(value: str | None) -> str | None:
    if not value:
        return None
    stripped = value.strip()
    return stripped if _VISITOR_ID_RE.fullmatch(stripped) else None


def extract_visitor_id(request: Request | None) -> str | None:
    if request is None:
        return None
    return normalize_visitor_id(request.headers.get(VISITOR_ID_HEADER))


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
