"""Internal-only anonymous public-page activity capture (#973)."""

from __future__ import annotations

import logging

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from app.core.database import get_session
from app.services import user_activity

logger = logging.getLogger(__name__)
router = APIRouter()


class PublicPageBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    path: str = Field(max_length=256)
    source: str | None = Field(default=None, max_length=32)
    crawler: str | None = Field(default=None, max_length=64)


@router.post(
    "/activity/public-page", status_code=status.HTTP_204_NO_CONTENT, include_in_schema=False
)
def record_public_page(
    body: PublicPageBody, request: Request, session: Session = Depends(get_session)
) -> Response:
    if request.headers.get("x-forwarded-host"):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not Found")
    detail: dict[str, object] = {**user_activity.visitor_detail(request), **body.model_dump()}
    user_activity.record(session, None, "public_page", detail, request)
    try:
        session.commit()
    except Exception:
        logger.error("Public page activity commit failed")
        session.rollback()
    return Response(status_code=status.HTTP_204_NO_CONTENT)
