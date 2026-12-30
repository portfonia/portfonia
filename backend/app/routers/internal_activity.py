"""Internal-only anonymous public-page activity capture (#973)."""

from __future__ import annotations

import logging
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from pydantic import BaseModel, ConfigDict, field_validator
from sqlalchemy.orm import Session

from app.core.database import get_session
from app.services import user_activity

logger = logging.getLogger(__name__)

router = APIRouter()

_INTERNAL_HOSTS = frozenset({"backend", "localhost", "127.0.0.1", "::1", "testserver"})
_LOCALE_PREFIXES = ("/es", "/zh-Hans", "/zh-Hant")

SourceGroup = Literal[
    "ChatGPT",
    "Perplexity",
    "Claude",
    "Gemini",
    "Copilot",
    "Bing",
    "DuckDuckGo",
    "GitHub",
    "Google",
    "Other",
]


def _normalize_public_path(raw: str) -> str:
    value = raw.strip()
    if not value.startswith("/") or len(value) > 256 or "?" in value or "#" in value:
        raise ValueError("path must be a normalized path without query or fragment")
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in value):
        raise ValueError("path contains control characters")
    if len(value) > 1 and value.endswith("/"):
        value = value[:-1]
    for prefix in _LOCALE_PREFIXES:
        if value == prefix:
            return "/"
        if value.startswith(f"{prefix}/"):
            return value[len(prefix) :]
    return value


def _require_internal_host(request: Request) -> None:
    if request.headers.get("x-forwarded-host"):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not Found")
    raw_host = (request.headers.get("host") or "").strip().lower()
    if raw_host.startswith("["):
        hostname = raw_host.partition("]")[0].lstrip("[")
    else:
        hostname = raw_host.partition(":")[0]
    if hostname not in _INTERNAL_HOSTS:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not Found")


class PublicPageActivityBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    path: str
    source: SourceGroup | None = None
    visitor_id: str | None = None

    @field_validator("path")
    @classmethod
    def validate_path(cls, value: str) -> str:
        return _normalize_public_path(value)

    @field_validator("visitor_id")
    @classmethod
    def validate_visitor_id(cls, value: str | None) -> str | None:
        return user_activity.normalize_visitor_id(value)


@router.post(
    "/activity/public-page",
    status_code=status.HTTP_204_NO_CONTENT,
    include_in_schema=False,
)
def record_public_page_activity(
    body: PublicPageActivityBody,
    request: Request,
    session: Session = Depends(get_session),
) -> Response:
    _require_internal_host(request)
    user_activity.record(
        session,
        None,
        "public_page",
        {
            "path": body.path,
            "source": body.source,
            "visitor_id": body.visitor_id,
        },
        request,
    )
    try:
        session.commit()
    except Exception:
        logger.error("Public page activity commit failed")
        session.rollback()
    return Response(status_code=status.HTTP_204_NO_CONTENT)
