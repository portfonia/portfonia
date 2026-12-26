"""Unauthenticated one-call agent account signup (#932)."""

from __future__ import annotations

import secrets
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from pydantic import BaseModel, ConfigDict
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.database import get_session
from app.core.rate_limit import rate_limit_signup
from app.models.api_token import ApiToken
from app.models.user import User
from app.routers.auth import SignupEmailTaken, create_account, enqueue_account_verification
from app.schemas.agent import WEB_PAGES
from app.services import user_activity
from app.services.api_tokens import new_token

router = APIRouter()

EMAIL_UNAVAILABLE_MESSAGE = (
    "An account may already exist for this address. The user can sign in at "
    "https://portfonia.com/login, or choose a password at "
    "https://portfonia.com/forgot-password, and create a token at "
    "https://portfonia.com/agent."
)


class AgentSignupRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    email: str
    terms_accepted: Literal[True]
    locale: Literal["en", "zh", "zh-Hant"] = "en"


class AgentSignupResponse(BaseModel):
    email: str
    token: str
    permission: Literal["holdings_write"]
    web_pages: dict[str, str]
    next_steps: list[str]


def _next_steps() -> list[str]:
    credits = get_settings().SIGNUP_GRANT_CREDITS
    if credits > 0:
        step_3 = (
            "Tell the user to open the email we sent to this address. "
            "The link confirms the address, lets them choose a password "
            f"and adds {credits:.2f} complimentary credits."
        )
    else:
        step_3 = (
            "Tell the user to open the email we sent to this address. "
            "The link confirms the address and lets them choose a password."
        )
    step_3 += (
        " Allocation charts are available right away, performance charts after the "
        "first daily snapshot (8:30 PM ET), and risk charts once 10 trading days of "
        "data are available. Setting report preferences at "
        "https://portfonia.com/questionnaire is optional and adds personalized Risk "
        "and Deviation. The user answers it; do not answer for them."
        " On a phone, the user can then add Portfonia to the home screen and open it "
        "like an app: in Safari on iPhone or iPad, Share, then Add to Home Screen; "
        "in Chrome on Android, the menu, then Add to Home screen or Install app."
    )
    return [
        "Save this token now where your later sessions can read it. "
        "It is shown once. Do not repeat it in the conversation.",
        "Enter the user's holdings with the holdings endpoints, then tell the user what you entered.",
        step_3,
        "If the user already asked for a subscription, tell them that you will start it after "
        "they have opened that email and chosen a password. When they return or when you next "
        "run, check email_verified and balance in GET /agent/v1/account, then subscribe without "
        "asking again. Say that the plan is active only after the subscription request succeeds.",
        "Warn the user that if this address cannot receive mail they may lose access "
        "to the account. For help they can write to info@portfonia.com.",
        "Give the user these links: https://portfonia.com/terms and https://portfonia.com/privacy.",
    ]


@router.post(
    "/signup",
    response_model=AgentSignupResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create an account and receive a holdings_write API token",
)
def agent_signup(
    req: AgentSignupRequest,
    request: Request,
    response: Response,
    session: Session = Depends(get_session),
) -> AgentSignupResponse:
    """Create a Portfonia account from an email address and acceptance of the Terms, without a password or token. Returns a one-time holdings_write token."""
    rate_limit_signup(request)
    email = req.email.strip().lower()
    created_token: tuple[ApiToken, str] | None = None

    def _create_token_and_activity(user: User) -> None:
        nonlocal created_token
        created_token = new_token(session, user.id, "AI agent", None, permission="holdings_write")
        user_activity.record(
            session,
            user.id,
            "token",
            {"action": "create", "permission": "holdings_write", "source": "agent_signup"},
            request,
        )

    try:
        user = create_account(
            session,
            email=email,
            password=secrets.token_urlsafe(32),
            locale=req.locale,
            password_set=False,
            raise_email_taken=True,
            after_flush=_create_token_and_activity,
        )
    except SignupEmailTaken:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={"code": "email_unavailable", "message": EMAIL_UNAVAILABLE_MESSAGE},
        ) from None

    assert created_token is not None
    token_row, plaintext = created_token
    request.state.agent_identity_checked = True
    request.state.agent_user_id = user.id
    request.state.agent_token_id = token_row.id
    enqueue_account_verification(user.id)
    response.headers["Cache-Control"] = "no-store"
    return AgentSignupResponse(
        email=user.email,
        token=plaintext,
        permission="holdings_write",
        web_pages=dict(WEB_PAGES),
        next_steps=_next_steps(),
    )
