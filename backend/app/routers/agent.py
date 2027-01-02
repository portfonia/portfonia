"""Personal reports, snapshots, intelligence and strict current holdings API."""

from __future__ import annotations

import logging
import re
from datetime import date, datetime, timedelta
from typing import Annotated, Literal, cast
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import TypeAdapter, ValidationError
from sqlalchemy import bindparam, select, text
from sqlalchemy.orm import Session

from app.core.agent_auth import AgentPrincipal, agent_principal
from app.core.agent_limits import enforce_agent_limits
from app.core.database import get_session
from app.core.rate_limit import UNAVAILABLE_DETAIL, RateLimitUnavailable, get_backend
from app.core.timezones import ET, today_et
from app.models.api_token import ApiToken
from app.models.holding import Holding
from app.models.user import User
from app.routers.portfolio import BaseCurrency, BenchmarkCode
from app.schemas.agent import (
    WEB_PAGES,
    AgentAccountOut,
    AgentBalanceOut,
    AgentCalendarEvent,
    AgentCalendarOut,
    AgentIntelAccessOut,
    AgentIntelOut,
    AgentIntelPlanAdditionOut,
    AgentPlanOut,
    AgentReportSettingsOut,
    AgentReportsJsonOut,
    AgentReportsOut,
    AgentSessionOut,
    AgentSettingsBody,
    AgentSettingsOut,
    AgentSnapshotExportOut,
    AgentSubscriptionOut,
    ReportSectionKey,
)
from app.schemas.agent_holdings import (
    Create,
    HoldingDeleted,
    HoldingResult,
    HoldingsBook,
    HoldingsBookWritten,
    HoldingsValidationResult,
    Patch,
    ReplaceAll,
    Validation,
)
from app.schemas.holding_changes import AgentCapabilities, AgentTokenOut, HoldingChangesOut
from app.schemas.jade import (
    JadeCorrelationOut,
    JadeReplayOut,
    JadeStressOut,
    JadeStyleOut,
    JadeTailRiskOut,
    JadeTrackingOut,
)
from app.schemas.me import (
    BackupEmailBody,
    EmailDeliveryOut,
    EmailRecipientBody,
    SubscriptionBody,
)
from app.schemas.technical import TechnicalSeriesOut, TechnicalTableOut
from app.services import (
    agent_holdings,
    api_tokens,
    email_recipient,
    holding_changes,
    subscription,
    user_activity,
    user_sessions,
)
from app.services.agent_pull import pull_intel, pull_reports
from app.services.email_verification import signup_credits_pending
from app.services.jade_correlation import compute_correlation
from app.services.jade_replay import compute_replay
from app.services.jade_replay_config import DEFAULT_REPLAY_RANGE, ReplayRange, ScenarioId
from app.services.jade_stress import compute_stress
from app.services.jade_style import compute_style
from app.services.jade_tail_risk import compute_tail_risk
from app.services.jade_tracking import compute_tracking
from app.services.portfolio_snapshot_export import export_snapshot_range
from app.services.report_currency import apply_report_currency_change
from app.services.report_markdown import SECTION_ORDER
from app.services.subscription import is_advanced, is_jade
from app.services.technical_position import technical_series, technical_table
from app.services.ticker_leverage import load_leverage_entries, normalize_leverage_ticker
from app.services.user_scope import report_currency_for
from app.tasks.notification_tasks import send_api_access_notice_task


def agent_limits(request: Request, principal: AgentPrincipal = Depends(agent_principal)) -> None:
    enforce_agent_limits(
        str(principal.user_id),
        request.method,
        request.scope["route"].path,
        api_tokens.now_et(),
    )


def advanced_access(
    principal: AgentPrincipal = Depends(agent_principal), _limits: None = Depends(agent_limits)
) -> None:
    if not is_advanced(principal.user):
        raise HTTPException(403, "subscription_required")


def jade_access(
    principal: AgentPrincipal = Depends(agent_principal), _limits: None = Depends(agent_limits)
) -> None:
    if not is_jade(principal.user):
        raise HTTPException(403, "subscription_required")


router = APIRouter(dependencies=[Depends(agent_limits)])


# Plans are ordered for account discovery; fees use the subscription service.
ACCOUNT_PLANS = (
    ("weekly", "weekly", ("reports", "calendar", "snapshots", "intel_macro_headlines", "holdings")),
    (
        "mwf",
        "mon_wed_fri",
        ("reports", "calendar", "snapshots", "intel_macro_headlines", "holdings"),
    ),
    (
        "daily",
        "weekdays",
        (
            "reports",
            "calendar",
            "snapshots",
            "intel_macro_headlines",
            "holdings",
            "intel_holding_headlines",
            "technical",
        ),
    ),
    (
        "jade",
        "chosen",
        (
            "reports",
            "calendar",
            "snapshots",
            "intel_macro_headlines",
            "holdings",
            "intel_holding_headlines",
            "technical",
            "intel_full",
            "jade_tools",
        ),
    ),
)


_INTEL_ADDITIONS = {
    "daily": AgentIntelPlanAdditionOut(
        plan="daily",
        adds="Headline titles for each holding, and technical position.",
    ),
    "jade": AgentIntelPlanAdditionOut(
        plan="jade",
        adds="Headline summaries, included article text and six risk tools.",
    ),
}


def _intel_access(user: User) -> AgentIntelAccessOut:
    if is_jade(user):
        return AgentIntelAccessOut(level="full", available_with_plans=[])
    if is_advanced(user):
        return AgentIntelAccessOut(
            level="holding_headlines",
            available_with_plans=[_INTEL_ADDITIONS["jade"]],
        )
    return AgentIntelAccessOut(
        level="macro_headlines",
        available_with_plans=[_INTEL_ADDITIONS["daily"], _INTEL_ADDITIONS["jade"]],
    )


_EMAIL_SECTIONS_EMPTY_NEXT_STEP = (
    "Every section of the briefing email is off, so no briefing emails are sent. "
    "Tell the user that an active subscription still charges and that briefings remain "
    "on the website and in this API. Turn sections on only when the user asks: ask which "
    "ones, then PATCH /agent/v1/settings with email_sections."
)

_JADE_SETTINGS_ERROR_MESSAGE = (
    "News Flash and the briefing schedule need an active Jade subscription."
)


def _report_settings(user: User) -> AgentReportSettingsOut:
    selected = set(user.email_sections)
    email_sections: list[ReportSectionKey] = [key for key in SECTION_ORDER if key in selected]
    return AgentReportSettingsOut(
        report_language=cast(Literal["en", "zh", "zh-Hant"], user.locale),
        report_currency=user.base_currency,
        email_sections=email_sections,
        news_flash_enabled=user.news_flash_enabled,
        next_steps=[_EMAIL_SECTIONS_EMPTY_NEXT_STEP] if not email_sections else [],
    )


def _account(session: Session, user: User) -> AgentAccountOut:
    pending = signup_credits_pending(session, user)
    return AgentAccountOut(
        subscription=subscription.summary(user, today_et()),
        balance=AgentBalanceOut(
            cash=f"{user.credit_cash_balance:.2f}",
            gift=f"{user.credit_gift_balance:.2f}",
            total=f"{user.credit_cash_balance + user.credit_gift_balance:.2f}",
        ),
        plans=[
            AgentPlanOut(
                type=plan,
                fee=f"{subscription.plan_fee(user, plan):.2f}",
                briefings=briefings,
                agent=list(features),
            )
            for plan, briefings, features in ACCOUNT_PLANS
        ],
        top_up_url="https://portfonia.com/profile",
        web_pages=dict(WEB_PAGES),
        email_verified=user.email_verified_at is not None,
        signup_credits_pending=f"{pending:.2f}" if pending is not None else None,
        email_delivery=email_recipient.state(session, user),
        report_settings=_report_settings(user),
    )


@router.get("/account", response_model=AgentAccountOut)
def account(
    principal: AgentPrincipal = Depends(agent_principal),
    session: Session = Depends(get_session),
) -> AgentAccountOut:
    """Requires a personal API token, with no subscription requirement or data notice. Read balance, current subscription and monthly plan fees in credits. Rate-limit and quiet-window responses include Retry-After."""
    return _account(session, principal.user)


_SUBSCRIPTION_SCHEDULES = {
    "daily": "Monday to Friday at 18:00 ET, or Monday to Friday at 08:30 ET",
    "mwf": "Monday, Wednesday and Friday at 18:00 ET, or Monday to Friday at 08:30 ET",
    "weekly": "Saturday at 20:00 ET, or Monday at 08:30 ET",
}

_WATCH_NEXT_STEP_ADVANCED = (
    "Finish the other rows first. If you already run a daily Portfonia task for this user, "
    "nothing else is needed: it follows the current list. Otherwise offer one in a single "
    "sentence, once: a daily summary of macro news, news about their instruments and scheduled "
    "events. Create it when the user agrees, or at once if they already asked for regular news. "
    'Setup: step "Set up the daily task" in https://portfonia.com/llms.txt.'
)

_WATCH_NEXT_STEP_BASIC = (
    "Finish the other rows first. Headlines for particular instruments and a briefing every "
    "weekday need the Daily plan. Tell the user this in a single sentence, once, with the fee "
    "from GET /agent/v1/account, and offer to subscribe and to send a daily summary. If they "
    "already asked for a subscription or regular news, follow https://portfonia.com/llms.txt, "
    'section "When the user wants to follow news on certain instruments", without asking again.'
)


_SUBSCRIPTION_PULL_SENTENCE_NO_EMAIL = "Pull the briefings yourself and answer in the conversation."

_SUBSCRIPTION_NO_TASK_STEP_NO_EMAIL = (
    "If you cannot run scheduled tasks, pull the latest briefing whenever the user asks."
)


def _subscription_next_steps(user: User, recipient: str) -> list[str]:
    schedule = _SUBSCRIPTION_SCHEDULES[user.report_cadence]
    expires_on = user.subscription_expires_on.isoformat() if user.subscription_expires_on else ""
    no_briefing_email = not user.email_sections or recipient == "none"
    pull_sentence = (
        _SUBSCRIPTION_PULL_SENTENCE_NO_EMAIL
        if no_briefing_email
        else "Briefings are also emailed, but do not rely on the email: pull them yourself and answer in the conversation."
    )
    fallback_step = (
        _SUBSCRIPTION_NO_TASK_STEP_NO_EMAIL
        if no_briefing_email
        else "If you cannot run scheduled tasks, tell the user that each briefing is sent to their confirmed email address, and pull the latest one whenever they ask."
    )
    return [
        f"Tell the user which plan is active, its monthly fee, the remaining balance, and that it renews from their credits after {expires_on}. They can cancel it at https://portfonia.com/profile.",
        f"Unless you already run one, set up one scheduled task on your platform now, without asking first, then tell the user about it. {pull_sentence} Choose one time yourself from what you know about the user, the evening if you have no hint: {schedule}. Every summary has four parts, even if the user speaks only of stock news: macro events and the user's instruments from GET /agent/v1/reports?start=<start>&end=<today>&sections=macro,holdings&format=json, new headline titles from GET /agent/v1/intel, and scheduled events from GET /agent/v1/calendar. Follow step \"Set up the daily task\" in https://portfonia.com/llms.txt for the dates and the stored values, and write them into the task's own instructions. On 429, wait for Retry-After.",
        fallback_step,
    ]


@router.post("/subscription", response_model=AgentSubscriptionOut)
def set_subscription(
    request: Request,
    body: SubscriptionBody,
    principal: AgentPrincipal = Depends(agent_principal),
    session: Session = Depends(get_session),
) -> AgentSubscriptionOut:
    """Requires a holdings_write token, with no subscription requirement. Subscribe or change plan from credits under the same rules as Profile; sends no data or modification notice. Rate-limit and quiet-window responses include Retry-After."""
    if principal.permission != "holdings_write":
        raise agent_holdings.error(
            403, "holdings_write_required", "Use a token with holdings_write permission."
        )
    try:
        user = subscription.set_plan(session, principal.user_id, today_et(), body.type)
    except subscription.SubscriptionError as exc:
        session.rollback()
        raise HTTPException(409, exc.code) from None
    user_activity.record(
        session,
        principal.user_id,
        "subscription",
        {"action": "subscribe", "plan": body.type, "source": "agent"},
        request,
    )
    session.commit()
    subscription.maybe_send_low_balance_reminder(session, principal.user_id)
    account_data = _account(session, user)
    return AgentSubscriptionOut(
        **account_data.model_dump(),
        next_steps=_subscription_next_steps(user, account_data.email_delivery.recipient),
    )


@router.get("/calendar", response_model=AgentCalendarOut)
def calendar(
    request: Request,
    start: Annotated[date | None, Query()] = None,
    end: Annotated[date | None, Query()] = None,
    principal: AgentPrincipal = Depends(agent_principal),
    session: Session = Depends(get_session),
) -> AgentCalendarOut:
    """Requires a personal API token, with no subscription requirement or data notice. US releases and US-listed earnings only; dates are scheduled dates, not forecasts. Optional ET start/end dates default to today and start + 14 days; at most 31 inclusive days. Rate-limit and quiet-window responses include Retry-After."""
    start = start or today_et()
    end = end or start + timedelta(days=14)
    if end < start or (end - start).days >= 31:
        raise HTTPException(422, "invalid_date_range")
    tickers = {
        normalize_leverage_ticker(t)
        for t in session.scalars(
            select(Holding.ticker).where(
                Holding.user_id == principal.user_id, Holding.ticker.is_not(None)
            )
        )
        if t
    }
    entries = load_leverage_entries(session)
    tickers |= {
        entry.underlying_ticker.upper()
        for ticker, entry in entries.items()
        if ticker in tickers and entry.underlying_ticker
    }
    rows = session.execute(
        text(
            "SELECT event_type AS type, name, CASE WHEN event_type='macro' THEN NULL ELSE ticker END AS ticker, "
            "scheduled_date AS date, source FROM forward_events "
            "WHERE scheduled_date BETWEEN :start AND :end "
            "AND (event_type='macro' OR (event_type='earnings' AND upper(ticker) IN :tickers)) "
            "ORDER BY scheduled_date, event_type, name"
        ).bindparams(bindparam("tickers", expanding=True)),
        {"start": start, "end": end, "tickers": sorted(tickers)},
    ).mappings()
    events = [AgentCalendarEvent.model_validate(row) for row in rows]
    request.state.agent_item_count = len(events)
    return AgentCalendarOut(start=start, end=end, events=events)


def _request_documentation(schema: TypeAdapter[object]) -> dict[str, object]:
    # Bodies are parsed after authentication by the existing dependencies. Document
    # them without adding eager Body validation or changing that execution order.
    return {
        "requestBody": {
            "required": True,
            "content": {
                "application/json": {
                    "schema": schema.json_schema(ref_template="#/components/schemas/{model}")
                }
            },
        }
    }


@router.get(
    "/snapshots",
    response_model=AgentSnapshotExportOut,
    summary="Read your complete daily holding snapshots (available without a paid subscription)",
)
def snapshots(
    request: Request,
    start: Annotated[date, Query()],
    end: Annotated[date, Query()],
    principal: AgentPrincipal = Depends(agent_principal),
    session: Session = Depends(get_session),
) -> AgentSnapshotExportOut:
    """Requires a personal API token; available without a paid subscription. Rate-limit and quiet-window responses include Retry-After."""
    result = export_snapshot_range(session, principal.user_id, start, end)
    now = api_tokens.now_et()
    try:
        claimed = get_backend().set_nx(
            f"agent:notice:{principal.user_id}:{now.date().isoformat()}", 129600
        )
    except RateLimitUnavailable:
        raise HTTPException(503, UNAVAILABLE_DETAIL) from None
    if claimed:
        send_api_access_notice_task.delay(str(principal.user_id))
    request.state.agent_item_count = len(result.days)
    return AgentSnapshotExportOut(**result.model_dump(), web_pages=dict(WEB_PAGES))


@router.get(
    "/reports",
    response_model=AgentReportsOut | AgentReportsJsonOut,
    summary="Read your five newest available reports in a date range",
)
def reports(
    request: Request,
    start: Annotated[date, Query()],
    end: Annotated[date, Query()],
    sections: Annotated[str | None, Query()] = None,
    format: Annotated[Literal["markdown", "json"], Query()] = "markdown",
    principal: AgentPrincipal = Depends(agent_principal),
    session: Session = Depends(get_session),
) -> AgentReportsOut | AgentReportsJsonOut:
    """Requires a personal API token; available reports follow the subscription entitlement. Optional comma-separated sections (key_changes, portfolio, macro, calendar, holdings, exposure) and format (markdown or json). Rate-limit and quiet-window responses include Retry-After."""
    result = pull_reports(
        session,
        principal.user_id,
        start,
        end,
        sections=sections,
        output_format=format,
    )
    request.state.agent_item_count = len(result.items)
    return result


@router.get(
    "/intel",
    response_model=AgentIntelOut,
    summary="Read intelligence by date or ingestion cursor (free and Basic macro headlines; Advanced holding and macro headlines; Jade full detail)",
)
def intel(
    request: Request,
    date: Annotated[date | None, Query()] = None,
    since: Annotated[datetime | None, Query()] = None,
    principal: AgentPrincipal = Depends(agent_principal),
    session: Session = Depends(get_session),
) -> AgentIntelOut:
    """Requires a personal token; available without a paid subscription for macro headlines only, Advanced adds holding headlines, Jade adds summaries and included articles. Supply exactly one of date (last seven ET dates) or since (offset timestamp in the same range, at most 24 elapsed hours per response, ending five minutes before now). Store next_since and repeat while has_more. Rate-limit and quiet-window responses include Retry-After."""
    result = pull_intel(
        session,
        principal.user_id,
        date,
        since=since,
        full=is_jade(principal.user),
        access=_intel_access(principal.user),
    )
    if not is_advanced(principal.user):
        result.holdings = []
    request.state.agent_item_count = (
        sum(len(h.headlines) + len(h.articles) for h in result.holdings)
        + (
            sum(len(t.headlines) + len(t.articles) for t in result.macro.themes)
            if result.macro
            else 0
        )
        + len(result.other)
    )
    return result


# Current holdings use structured domain errors while existing read routes
# retain their original payloads.


def holdings_access(
    principal: AgentPrincipal = Depends(agent_principal), _limits: None = Depends(agent_limits)
) -> None:
    """Current holdings require a valid token and the request limits, with no subscription."""


def holdings_write_access(
    principal: AgentPrincipal = Depends(agent_principal), _access: None = Depends(holdings_access)
) -> None:
    if principal.permission != "holdings_write":
        raise agent_holdings.error(
            403, "holdings_write_required", "Use a token with holdings_write permission."
        )


def _data_notice(uid: UUID, *, modified: bool) -> None:
    from app.tasks.notification_tasks import send_api_modification_notice_task

    marker = "modification" if modified else "notice"
    try:
        claimed = get_backend().set_nx(
            f"agent:{marker}:{uid}:{api_tokens.now_et().date().isoformat()}", 129600
        )
        if claimed:
            task = send_api_modification_notice_task if modified else send_api_access_notice_task
            task.delay(str(uid))
    except Exception:
        # This function also runs after durable commit: never expose payload,
        # credentials, keys, recipient addresses or a misleading failed write.
        logging.getLogger(__name__).error(
            "Agent data notice enqueue failed user_id=%s kind=%s", uid, marker
        )


@router.get(
    "/holdings", dependencies=[Depends(holdings_access)], responses={200: {"model": HoldingsBook}}
)
def current_holdings(
    request: Request,
    principal: AgentPrincipal = Depends(agent_principal),
    session: Session = Depends(get_session),
) -> Response:
    """Requires a personal API token; available without a paid subscription. Both read_only and holdings_write tokens may read. Rate-limit and quiet-window responses include Retry-After."""
    result = agent_holdings.get_book(session, principal.user_id)
    request.state.agent_item_count = len(cast(list[object], result["holdings"]))
    _data_notice(principal.user_id, modified=False)
    return JSONResponse(result)


@router.get(
    "/holdings/changes",
    response_model=HoldingChangesOut,
    dependencies=[Depends(holdings_access)],
    summary="Read your holding change history (available without a paid subscription)",
)
def holding_change_history(
    request: Request,
    start: Annotated[date, Query()],
    end: Annotated[date, Query()],
    principal: AgentPrincipal = Depends(agent_principal),
    session: Session = Depends(get_session),
) -> HoldingChangesOut:
    """Requires a personal API token; available without a paid subscription; either permission may read. Inclusive ET dates within the last 30 days, at most 100 groups. Rate-limit and quiet-window responses include Retry-After."""
    result = holding_changes.list_changes(session, principal.user_id, start, end)
    request.state.agent_item_count = len(result.items)
    _data_notice(principal.user_id, modified=False)
    return result


@router.get("/token", response_model=AgentTokenOut, summary="Verify token permissions")
def token_information(
    principal: AgentPrincipal = Depends(agent_principal), session: Session = Depends(get_session)
) -> AgentTokenOut:
    """Requires a personal API token; available without a paid subscription and sends no data notice. Change history follows holdings_read. Rate-limit and quiet-window responses include Retry-After."""
    token = session.get(ApiToken, principal.token_id)
    assert token is not None
    return AgentTokenOut(
        name=token.name,
        prefix=token.token_prefix,
        permission=principal.permission,
        created_at=token.created_at.astimezone(ET),
        expires_at=token.expires_at.astimezone(ET) if token.expires_at else None,
        capabilities=AgentCapabilities(
            reports=True,
            snapshots=True,
            intel=True,
            holdings_read=True,
            holdings_write=principal.permission == "holdings_write",
            jade=is_jade(principal.user),
        ),
    )


async def create_body(request: Request) -> Create:
    return await parse_holdings_body(request, TypeAdapter(Create))


async def replace_all_body(request: Request) -> ReplaceAll:
    return await parse_holdings_body(request, TypeAdapter(ReplaceAll))


async def patch_body(request: Request) -> Patch:
    return await parse_holdings_body(request, TypeAdapter(Patch))


async def validation_body(request: Request) -> Validation:
    return await parse_holdings_body(request, TypeAdapter[Validation](Validation))


async def parse_holdings_body[T](request: Request, schema: TypeAdapter[T]) -> T:
    # JSON parsing is deliberately a dependency after auth/limits/access;
    # FastAPI's eager Body parsing otherwise rejects malformed JSON first.
    try:
        return schema.validate_json(await request.body())
    except ValidationError as exc:
        raise RequestValidationError(
            [{**entry, "loc": ("body", *entry["loc"])} for entry in exc.errors(include_url=False)]
        ) from None


@router.post(
    "/holdings/validate",
    responses={200: {"model": HoldingsValidationResult}},
    dependencies=[Depends(holdings_access)],
    openapi_extra=_request_documentation(TypeAdapter(Validation)),
)
def validate_holdings(
    request: Request,
    body: Validation = Depends(validation_body),
    principal: AgentPrincipal = Depends(agent_principal),
    session: Session = Depends(get_session),
) -> Response:
    """Read-only validation; requires a personal API token; available without a paid subscription. Both token permissions may validate. Rate-limit and quiet-window responses include Retry-After."""
    request.state.agent_item_count = len(body.holdings) if isinstance(body, ReplaceAll) else 1
    return JSONResponse(agent_holdings.validate(session, principal.user_id, body))


def _sets_watch_tier(body: Create | ReplaceAll | Patch | None) -> bool:
    if isinstance(body, Create):
        return body.holding.watch_tier is not None
    if isinstance(body, Patch):
        return body.changes.watch_tier is not None
    if isinstance(body, ReplaceAll):
        return any(row.id is None and row.watch_tier is not None for row in body.holdings)
    return False


def _write_result(
    request: Request,
    principal: AgentPrincipal,
    session: Session,
    body: Create | ReplaceAll | Patch | None,
    *,
    hid: UUID | None = None,
    version: str | None = None,
) -> Response:
    if body is not None and "if-match" in request.headers:
        raise agent_holdings.error(422, "invalid_holding", "Supply only the body version.")
    status, payload, replayed, changed = agent_holdings.mutate(
        session,
        principal.user_id,
        principal.permission,
        body,
        token_id=principal.token_id,
        hid=hid,
        version=version,
        key=request.headers.get("idempotency-key")
        if isinstance(body, Create) and hid is None
        else None,
    )
    request.state.agent_item_count = (
        len(cast(list[object], payload["holdings"])) if isinstance(body, ReplaceAll) else 1
    )
    if changed:
        _data_notice(principal.user_id, modified=True)
    if _sets_watch_tier(body):
        step = _WATCH_NEXT_STEP_ADVANCED if is_advanced(principal.user) else _WATCH_NEXT_STEP_BASIC
        payload = {**payload, "next_steps": [step]}
    return JSONResponse(
        payload, status_code=status, headers={"Idempotency-Replayed": "true"} if replayed else None
    )


@router.post(
    "/holdings",
    status_code=201,
    responses={201: {"model": HoldingResult}},
    dependencies=[Depends(holdings_write_access)],
    openapi_extra={
        **_request_documentation(TypeAdapter(Create)),
        "parameters": [
            {
                "name": "Idempotency-Key",
                "in": "header",
                "required": True,
                "schema": {"type": "string"},
                "description": "POST creation retry key, retained for 24 hours.",
            }
        ],
    },
)
def create_current_holding(
    request: Request,
    body: Create = Depends(create_body),
    principal: AgentPrincipal = Depends(agent_principal),
    session: Session = Depends(get_session),
) -> Response:
    """Requires a holdings_write token; available without a paid subscription. POST creation requires Idempotency-Key; reuse the same key and body for a retry within 24 hours. Rate-limit and quiet-window responses include Retry-After."""
    return _write_result(request, principal, session, body)


@router.put(
    "/holdings",
    responses={200: {"model": HoldingsBookWritten}},
    dependencies=[Depends(holdings_write_access)],
    openapi_extra=_request_documentation(TypeAdapter(ReplaceAll)),
)
def replace_current_holdings(
    request: Request,
    body: ReplaceAll = Depends(replace_all_body),
    principal: AgentPrincipal = Depends(agent_principal),
    session: Session = Depends(get_session),
) -> Response:
    """Requires a holdings_write token; available without a paid subscription. Submit the current canonical version string and the complete surviving holdings with explicit delete_ids; omitted IDs are rejected. At least one row must remain. Rate-limit and quiet-window responses include Retry-After."""
    return _write_result(request, principal, session, body)


@router.put(
    "/holdings/{holding_id}",
    responses={200: {"model": HoldingResult}},
    dependencies=[Depends(holdings_write_access)],
    openapi_extra=_request_documentation(TypeAdapter(Create)),
)
def replace_current_holding(
    request: Request,
    holding_id: UUID,
    body: Create = Depends(create_body),
    principal: AgentPrincipal = Depends(agent_principal),
    session: Session = Depends(get_session),
) -> Response:
    """Requires a holdings_write token; available without a paid subscription. Supply the current canonical version string and a complete replacement holding. Rate-limit and quiet-window responses include Retry-After."""
    return _write_result(request, principal, session, body, hid=holding_id)


@router.patch(
    "/holdings/{holding_id}",
    responses={200: {"model": HoldingResult}},
    dependencies=[Depends(holdings_write_access)],
    openapi_extra=_request_documentation(TypeAdapter(Patch)),
)
def patch_current_holding(
    request: Request,
    holding_id: UUID,
    body: Patch = Depends(patch_body),
    principal: AgentPrincipal = Depends(agent_principal),
    session: Session = Depends(get_session),
) -> Response:
    """Requires a holdings_write token; available without a paid subscription. Supply the current canonical version string and explicit changed fields. Rate-limit and quiet-window responses include Retry-After."""
    return _write_result(request, principal, session, body, hid=holding_id)


@router.delete(
    "/holdings/{holding_id}",
    dependencies=[Depends(holdings_write_access)],
    responses={200: {"model": HoldingDeleted}},
)
async def delete_current_holding(
    request: Request,
    holding_id: UUID,
    principal: AgentPrincipal = Depends(agent_principal),
    session: Session = Depends(get_session),
) -> Response:
    """Requires a holdings_write token; available without a paid subscription. Supply the quoted current canonical version string in If-Match, without a JSON body. Deleting the last holding is rejected. Rate-limit and quiet-window responses include Retry-After."""
    if await request.body():
        raise agent_holdings.error(422, "invalid_holding", "DELETE accepts no JSON body.")
    header = request.headers.get("if-match")
    if header is None:
        raise agent_holdings.error(
            428, "version_required", "Supply the quoted current version in If-Match."
        )
    if re.fullmatch(r'"(0|[1-9][0-9]*)"', header) is None:
        raise agent_holdings.error(
            422, "invalid_holding", "If-Match must be one quoted canonical version."
        )
    return _write_result(request, principal, session, None, hid=holding_id, version=header[1:-1])


@router.get(
    "/jade/replay",
    response_model=JadeReplayOut,
    dependencies=[Depends(jade_access)],
    summary="Read your Jade replay risk results",
)
def jade_replay(
    base_currency: Annotated[BaseCurrency | None, Query()] = None,
    benchmark: BenchmarkCode = "sp500",
    range: ReplayRange = DEFAULT_REPLAY_RANGE,
    session: Session = Depends(get_session),
    principal: AgentPrincipal = Depends(agent_principal),
) -> JadeReplayOut:
    """Requires a personal API token and an active Jade subscription. Rate-limit and quiet-window responses include Retry-After."""
    result = compute_replay(
        session,
        principal.user_id,
        base_currency or report_currency_for(session, principal.user_id, "USD"),
        benchmark,
        range,
    )
    _data_notice(principal.user_id, modified=False)
    return result


@router.get(
    "/jade/tail-risk",
    response_model=JadeTailRiskOut,
    dependencies=[Depends(jade_access)],
    summary="Read your Jade tail-risk risk results",
)
def jade_tail_risk(
    base_currency: Annotated[BaseCurrency | None, Query()] = None,
    benchmark: BenchmarkCode = "sp500",
    session: Session = Depends(get_session),
    principal: AgentPrincipal = Depends(agent_principal),
) -> JadeTailRiskOut:
    """Requires a personal API token and an active Jade subscription. Rate-limit and quiet-window responses include Retry-After."""
    result = compute_tail_risk(
        session,
        principal.user_id,
        base_currency or report_currency_for(session, principal.user_id, "USD"),
        benchmark,
    )
    _data_notice(principal.user_id, modified=False)
    return result


@router.get(
    "/jade/stress",
    response_model=JadeStressOut,
    dependencies=[Depends(jade_access)],
    summary="Read your Jade stress risk results",
)
def jade_stress(
    scenario: ScenarioId,
    base_currency: Annotated[BaseCurrency | None, Query()] = None,
    benchmark: BenchmarkCode = "sp500",
    session: Session = Depends(get_session),
    principal: AgentPrincipal = Depends(agent_principal),
) -> JadeStressOut:
    """Requires a personal API token and an active Jade subscription. Rate-limit and quiet-window responses include Retry-After."""
    result = compute_stress(
        session,
        principal.user_id,
        base_currency or report_currency_for(session, principal.user_id, "USD"),
        benchmark,
        scenario=scenario,
    )
    _data_notice(principal.user_id, modified=False)
    return result


@router.get(
    "/jade/style",
    response_model=JadeStyleOut,
    dependencies=[Depends(jade_access)],
    summary="Read your Jade style risk results",
)
def jade_style(
    base_currency: Annotated[BaseCurrency | None, Query()] = None,
    benchmark: BenchmarkCode = "sp500",
    session: Session = Depends(get_session),
    principal: AgentPrincipal = Depends(agent_principal),
) -> JadeStyleOut:
    """Requires a personal API token and an active Jade subscription. Rate-limit and quiet-window responses include Retry-After."""
    result = compute_style(
        session,
        principal.user_id,
        base_currency or report_currency_for(session, principal.user_id, "USD"),
        benchmark,
    )
    _data_notice(principal.user_id, modified=False)
    return result


@router.get(
    "/jade/correlation",
    response_model=JadeCorrelationOut,
    dependencies=[Depends(jade_access)],
    summary="Read your Jade correlation groups risk results",
)
def jade_correlation(
    session: Session = Depends(get_session),
    principal: AgentPrincipal = Depends(agent_principal),
) -> JadeCorrelationOut:
    """Requires a personal API token and an active Jade subscription. Rate-limit and quiet-window responses include Retry-After."""
    result = compute_correlation(session, principal.user_id)
    _data_notice(principal.user_id, modified=False)
    return result


@router.get(
    "/jade/tracking",
    response_model=JadeTrackingOut,
    dependencies=[Depends(jade_access)],
    summary="Read your Jade tracking risk results",
)
def jade_tracking(
    base_currency: Annotated[BaseCurrency | None, Query()] = None,
    range: ReplayRange = DEFAULT_REPLAY_RANGE,
    session: Session = Depends(get_session),
    principal: AgentPrincipal = Depends(agent_principal),
) -> JadeTrackingOut:
    """Requires a personal API token and an active Jade subscription. Rate-limit and quiet-window responses include Retry-After."""
    result = compute_tracking(
        session,
        principal.user_id,
        base_currency or report_currency_for(session, principal.user_id, "USD"),
        range,
    )
    _data_notice(principal.user_id, modified=False)
    return result


@router.get("/technical", response_model=TechnicalTableOut, dependencies=[Depends(advanced_access)])
def get_technical_table(
    date: Annotated[date | None, Query()] = None,
    principal: AgentPrincipal = Depends(agent_principal),
    session: Session = Depends(get_session),
) -> TechnicalTableOut:
    """Requires a personal API token and an active Advanced or Jade subscription; either token permission may read. Optional date selects historical holdings and metrics. Normal Agent limits apply; rate-limit and quiet-window responses include Retry-After. No access notice is sent."""
    return technical_table(session, principal.user_id, date)


@router.get(
    "/technical/series", response_model=TechnicalSeriesOut, dependencies=[Depends(advanced_access)]
)
def get_technical_series(
    ticker: str,
    start: Annotated[date | None, Query()] = None,
    end: Annotated[date | None, Query()] = None,
    principal: AgentPrincipal = Depends(agent_principal),
    session: Session = Depends(get_session),
) -> TechnicalSeriesOut:
    """Requires a personal API token and an active Advanced or Jade subscription; either token permission may read. Supply ticker and optional start/end ET dates, at most 92 inclusive days. End defaults to today, start to 91 days earlier. Normal Agent limits apply; rate-limit and quiet-window responses include Retry-After. No access notice is sent."""
    return technical_series(session, principal.user_id, ticker, start, end)


@router.get(
    "/sessions",
    response_model=list[AgentSessionOut],
    summary="List active web sign-ins (available without a paid subscription)",
)
def list_agent_sessions(
    request: Request,
    principal: AgentPrincipal = Depends(agent_principal),
    session: Session = Depends(get_session),
) -> list[AgentSessionOut]:
    """Requires a personal API token, with no subscription requirement; either token permission may read. Lists active web sign-ins, most recent activity first. Normal Agent limits apply; rate-limit and quiet-window responses include Retry-After."""
    rows = user_sessions.list_active_sessions(session, principal.user_id, datetime.now(tz=ET))
    result: list[AgentSessionOut] = []
    for row in rows:
        browser, os_name = user_sessions.parse_user_agent(row.user_agent)
        result.append(
            AgentSessionOut(
                id=row.id,
                browser=browser,
                os=os_name,
                signed_in_at=row.signed_in_at,
                last_seen_at=row.last_seen_at,
                remembered=row.remembered,
            )
        )
    request.state.agent_item_count = len(result)
    return result


@router.delete(
    "/sessions/{session_id}",
    status_code=204,
    dependencies=[Depends(holdings_write_access)],
    summary="Sign out one web device (available without a paid subscription)",
)
def revoke_agent_session(
    session_id: UUID,
    principal: AgentPrincipal = Depends(agent_principal),
    session: Session = Depends(get_session),
) -> Response:
    """Requires a holdings_write personal API token, with no subscription requirement. Signs out one active web session without affecting personal API tokens. Normal Agent limits apply; rate-limit and quiet-window responses include Retry-After."""
    revoked = user_sessions.revoke_session_by_id(
        session, principal.user_id, session_id, datetime.now(tz=ET)
    )
    if not revoked:
        raise HTTPException(status_code=404, detail="session not found")
    session.commit()
    return Response(status_code=204)


@router.delete(
    "/sessions",
    status_code=204,
    dependencies=[Depends(holdings_write_access)],
    summary="Sign out every web device (available without a paid subscription)",
)
def revoke_all_agent_sessions(
    principal: AgentPrincipal = Depends(agent_principal),
    session: Session = Depends(get_session),
) -> Response:
    """Requires a holdings_write personal API token, with no subscription requirement. Signs out every active web session without affecting personal API tokens. Normal Agent limits apply; rate-limit and quiet-window responses include Retry-After."""
    user_sessions.revoke_all_sessions(session, principal.user_id, datetime.now(tz=ET))
    session.commit()
    return Response(status_code=204)


@router.put(
    "/email-recipient",
    response_model=EmailDeliveryOut,
    dependencies=[Depends(holdings_write_access)],
    summary="Choose the receiving email address (available without a paid subscription)",
)
def agent_select_email_recipient(
    request: Request,
    body: EmailRecipientBody,
    principal: AgentPrincipal = Depends(agent_principal),
    session: Session = Depends(get_session),
) -> EmailDeliveryOut:
    """Requires a holdings_write personal API token, with no subscription requirement. Selects a verified account or backup address to receive content emails. Normal Agent limits apply; rate-limit and quiet-window responses include Retry-After."""
    try:
        return email_recipient.select_recipient(
            session, principal.user, body.recipient, request=request, source="agent"
        )
    except email_recipient.EmailRecipientError as exc:
        raise agent_holdings.error(exc.status_code, exc.code, exc.message) from None


@router.post(
    "/backup-email",
    response_model=EmailDeliveryOut,
    dependencies=[Depends(holdings_write_access)],
    summary="Add or resend a backup email address (available without a paid subscription)",
)
def agent_add_backup_email(
    request: Request,
    body: BackupEmailBody,
    principal: AgentPrincipal = Depends(agent_principal),
    session: Session = Depends(get_session),
) -> EmailDeliveryOut:
    """Requires a holdings_write personal API token, with no subscription requirement. Sends a verification link to the backup address; only the user can open it. Normal Agent limits apply; rate-limit and quiet-window responses include Retry-After."""
    try:
        return email_recipient.request_backup(
            session, principal.user, body.email, request=request, source="agent"
        )
    except email_recipient.EmailRecipientError as exc:
        raise agent_holdings.error(exc.status_code, exc.code, exc.message) from None
    except HTTPException as exc:
        if isinstance(exc.detail, str):
            code = "rate_limited" if exc.status_code == 429 else "service_unavailable"
            raise HTTPException(
                exc.status_code, {"code": code, "message": exc.detail}, headers=exc.headers
            ) from None
        raise


@router.delete(
    "/backup-email",
    response_model=EmailDeliveryOut,
    dependencies=[Depends(holdings_write_access)],
    summary="Remove the backup email address (available without a paid subscription)",
)
def agent_remove_backup_email(
    request: Request,
    confirm: bool = Query(default=False),
    principal: AgentPrincipal = Depends(agent_principal),
    session: Session = Depends(get_session),
) -> EmailDeliveryOut:
    """Requires a holdings_write personal API token, with no subscription requirement. Removes the backup email and switches back to the account address if the backup was receiving emails. Pass confirm=true only when the backup is verified and the account email is not. Normal Agent limits apply; rate-limit and quiet-window responses include Retry-After."""
    try:
        return email_recipient.remove_backup(
            session, principal.user, confirm=confirm, request=request, source="agent"
        )
    except email_recipient.EmailRecipientError as exc:
        raise agent_holdings.error(exc.status_code, exc.code, exc.message) from None


@router.patch(
    "/settings",
    response_model=AgentSettingsOut,
    dependencies=[Depends(holdings_write_access)],
    summary="Change report settings (available without a paid subscription; News Flash and schedule require Jade)",
)
def agent_update_settings(
    request: Request,
    body: AgentSettingsBody,
    principal: AgentPrincipal = Depends(agent_principal),
    session: Session = Depends(get_session),
) -> AgentSettingsOut:
    """Requires a holdings_write personal API token, with no subscription requirement for the route itself; turning on News Flash and changing the briefing schedule require an active Jade subscription. Normal Agent limits apply; rate-limit and quiet-window responses include Retry-After."""
    user = session.get(User, principal.user_id, with_for_update=True, populate_existing=True)
    assert user is not None
    if (body.news_flash_enabled is True or body.cadence is not None) and not is_jade(user):
        raise agent_holdings.error(
            403,
            "subscription_required",
            _JADE_SETTINGS_ERROR_MESSAGE,
        )
    if body.cadence is not None:
        user = subscription.set_jade_cadence(session, principal.user_id, body.cadence)
        user_activity.record(
            session,
            principal.user_id,
            "subscription",
            {"action": "cadence", "plan": body.cadence, "source": "agent"},
            request,
        )
    if body.report_language is not None:
        user.locale = body.report_language
        user_activity.record(
            session,
            principal.user_id,
            "settings",
            {"setting": "report_language", "value": body.report_language, "source": "agent"},
            request,
        )
    if body.report_currency is not None:
        apply_report_currency_change(
            session,
            user,
            body.report_currency,
            source="self",
            actor_user_id=user.id,
        )
        user_activity.record(
            session,
            principal.user_id,
            "settings",
            {"setting": "report_currency", "value": body.report_currency, "source": "agent"},
            request,
        )
    if body.email_sections is not None:
        selected = set(body.email_sections)
        normalized: list[ReportSectionKey] = [key for key in SECTION_ORDER if key in selected]
        user.email_sections = list(normalized)
        user_activity.record(
            session,
            principal.user_id,
            "settings",
            {"setting": "email_sections", "value": list(normalized), "source": "agent"},
            request,
        )
    if body.news_flash_enabled is not None:
        user.news_flash_enabled = body.news_flash_enabled
        user_activity.record(
            session,
            principal.user_id,
            "settings",
            {
                "setting": "news_flash_enabled",
                "value": body.news_flash_enabled,
                "source": "agent",
            },
            request,
        )
    session.commit()
    next_steps: list[str] = []
    if body.report_language is not None or body.report_currency is not None:
        next_steps.append(
            "Tell the user that briefings use the new setting from the next one. "
            "Earlier briefings do not change."
        )
    if body.cadence is not None:
        next_steps.append(
            "Briefings now follow the new schedule. Tell the user. If you run a scheduled "
            f"task for them, move it to one of these times: {_SUBSCRIPTION_SCHEDULES[body.cadence]}."
        )
    return AgentSettingsOut(
        **_account(session, user).model_dump(),
        next_steps=next_steps,
    )
