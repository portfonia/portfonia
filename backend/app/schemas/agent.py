"""Agent audit metadata exposed to Ops, without portfolio content."""

import datetime as dt
from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict

from app.schemas.me import SubscriptionOut
from app.schemas.portfolio import SnapshotExportOut

WEB_PAGES: dict[str, str] = {
    "portfolio": "https://portfonia.com/portfolio",
    "performance": "https://portfonia.com/portfolio/performance",
    "account": "https://portfonia.com/profile",
}


class ApiAuditOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    occurred_at: datetime
    user_id: UUID | None
    token_id: UUID | None
    token_prefix: str | None
    endpoint: str
    params: dict[str, str]
    status_code: int
    item_count: int | None
    client_ip: str
    user_agent: str | None


class ApiAuditPage(BaseModel):
    rows: list[ApiAuditOut]
    truncated: bool


class RevokedTokensOut(BaseModel):
    revoked_count: int


class AgentReportOut(BaseModel):
    id: UUID
    report_date: dt.date
    type: Literal["daily", "mwf", "weekly", "manual", "other"]
    status: Literal["success", "skipped"]
    period_start: dt.datetime | None
    period_end: dt.datetime | None
    generated_at: dt.datetime | None
    report_md: str | None


class AgentReportsOut(BaseModel):
    start: dt.date
    end: dt.date
    total_in_range: int
    truncated: bool
    items: list[AgentReportOut]


ReportSectionKey = Literal["portfolio", "macro", "calendar", "holdings", "exposure"]


class AgentReportSectionOut(BaseModel):
    key: ReportSectionKey
    title: str
    markdown: str
    data: dict[str, Any] | None


class AgentReportJsonOut(BaseModel):
    id: UUID
    report_date: dt.date
    type: Literal["daily", "mwf", "weekly", "manual", "other"]
    status: Literal["success", "skipped"]
    period_start: dt.datetime | None
    period_end: dt.datetime | None
    generated_at: dt.datetime | None
    preamble: str
    sections: list[AgentReportSectionOut]
    disclaimer: str


class AgentReportsJsonOut(BaseModel):
    start: dt.date
    end: dt.date
    total_in_range: int
    truncated: bool
    items: list[AgentReportJsonOut]


class AgentHeadlineOut(BaseModel):
    title: str
    published_at: dt.datetime
    summary: str | None


class AgentArticleOut(BaseModel):
    title: str
    published_at: str | None
    body: str


class AgentHoldingIntelOut(BaseModel):
    identifier: str
    headlines: list[AgentHeadlineOut]
    articles: list[AgentArticleOut]


class AgentMacroThemeOut(BaseModel):
    theme: str
    headlines: list[AgentHeadlineOut]
    articles: list[AgentArticleOut]


class AgentMacroOut(BaseModel):
    source_report_id: UUID | None
    source_report_date: dt.date | None
    themes: list[AgentMacroThemeOut]


class AgentIntelPlanAdditionOut(BaseModel):
    plan: Literal["daily", "jade"]
    adds: str


class AgentIntelAccessOut(BaseModel):
    level: Literal["macro_headlines", "holding_headlines", "full"]
    available_with_plans: list[AgentIntelPlanAdditionOut]


class AgentIntelOut(BaseModel):
    detail: Literal["headlines", "full"]
    date: dt.date | None
    since: dt.datetime | None
    next_since: dt.datetime | None
    has_more: bool | None
    holdings: list[AgentHoldingIntelOut]
    macro: AgentMacroOut | None
    other: list[AgentArticleOut] = []
    access: AgentIntelAccessOut


class AgentBalanceOut(BaseModel):
    cash: str
    gift: str
    total: str


class AgentPlanOut(BaseModel):
    type: str
    fee: str
    briefings: str
    agent: list[str]


class AgentAccountOut(BaseModel):
    subscription: SubscriptionOut
    balance: AgentBalanceOut
    plans: list[AgentPlanOut]
    top_up_url: str
    web_pages: dict[str, str]
    email_verified: bool
    signup_credits_pending: str | None


class AgentSubscriptionOut(AgentAccountOut):
    next_steps: list[str]


class AgentSnapshotExportOut(SnapshotExportOut):
    web_pages: dict[str, str]


class AgentCalendarEvent(BaseModel):
    type: Literal["macro", "earnings"]
    name: str
    ticker: str | None
    date: dt.date
    source: str


class AgentCalendarOut(BaseModel):
    start: dt.date
    end: dt.date
    events: list[AgentCalendarEvent]
    coverage: Literal["us"] = "us"
