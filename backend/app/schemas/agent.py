"""Agent audit metadata exposed to Ops, without portfolio content."""

import datetime as dt
from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, field_validator, model_validator

from app.schemas.holdings import VALID_CURRENCIES
from app.schemas.me import EmailDeliveryOut, SubscriptionOut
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


ReportSectionKey = Literal["key_changes", "portfolio", "macro", "calendar", "holdings", "exposure"]


class AgentReportPortfolioHoldingOut(BaseModel):
    name: str | None = None
    ticker: str | None = None
    fund_code: str | None = None
    market: str | None = None
    broker: str | None = None
    asset_type: str | None = None
    asset_class: str | None = None
    currency: str | None = None
    value: float | None = None
    value_base: float | None = None
    weight: float | None = None
    price_as_of: str | None = None
    watch_tier: str | None = None


class AgentReportPortfolioDataOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    base_currency: str | None = None
    total_value: float | None = None
    fx_rates_as_of: dict[str, str]
    by_market: dict[str, float]
    by_currency: dict[str, float]
    by_asset_class: dict[str, float]
    holdings: list[AgentReportPortfolioHoldingOut]


class AgentReportCalendarEventOut(BaseModel):
    date: str | None = None
    type: str | None = None
    name: str | None = None
    ticker: str | None = None
    exposed_holdings: list[str]


class AgentReportCalendarDataOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    events: list[AgentReportCalendarEventOut]


class AgentReportConcentrationOut(BaseModel):
    top_holding_name: str | None = None
    top_holding_ratio: float | None = None
    top_holding_asset_class: str | None = None
    top3_ratio: float | None = None
    top_asset_class_name: str | None = None
    top_asset_class_ratio: float | None = None
    single_holding_watch: bool | None = None
    single_holding_high: bool | None = None
    top3_watch: bool | None = None
    asset_class_watch: bool | None = None
    asset_class_high: bool | None = None


class AgentReportConstituentOut(BaseModel):
    name: str | None = None
    identifier: str | None = None
    pct_change: float | None = None


class AgentReportPriceMoveOut(BaseModel):
    name: str | None = None
    identifier: str | None = None
    market: str | None = None
    theme: str | None = None
    window_net_pct: float | None = None
    d3_pct: float | None = None
    d5_pct: float | None = None
    max_day_pct: float | None = None
    max_day_date: str | None = None
    prev_close: float | None = None
    day_open: float | None = None
    day_high: float | None = None
    day_low: float | None = None
    day_close: float | None = None
    after_hours: float | None = None
    trigger: str | None = None
    constituents: list[AgentReportConstituentOut]


class AgentReportExposureDataOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    base_currency: str | None = None
    concentration: AgentReportConcentrationOut | None = None
    by_currency: dict[str, float]
    price_moves: list[AgentReportPriceMoveOut]


AgentReportSectionData = (
    AgentReportPortfolioDataOut | AgentReportCalendarDataOut | AgentReportExposureDataOut
)


class AgentReportSectionOut(BaseModel):
    key: ReportSectionKey
    title: str
    markdown: str
    data: AgentReportSectionData | None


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


class AgentReportSettingsOut(BaseModel):
    report_language: Literal["en", "zh", "zh-Hant"]
    report_currency: str
    email_sections: list[ReportSectionKey]
    news_flash_enabled: bool
    next_steps: list[str]


class AgentAccountOut(BaseModel):
    subscription: SubscriptionOut
    balance: AgentBalanceOut
    plans: list[AgentPlanOut]
    top_up_url: str
    web_pages: dict[str, str]
    email_verified: bool
    signup_credits_pending: str | None
    email_delivery: EmailDeliveryOut
    report_settings: AgentReportSettingsOut


class AgentSettingsBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    report_language: Literal["en", "zh", "zh-Hant"] | None = None
    report_currency: str | None = None
    email_sections: list[ReportSectionKey] | None = None
    news_flash_enabled: bool | None = None
    cadence: Literal["weekly", "mwf", "daily"] | None = None

    @field_validator("report_currency")
    @classmethod
    def _validate_report_currency(cls, v: str | None) -> str | None:
        if v is not None and v not in VALID_CURRENCIES:
            raise ValueError(f"unrecognized currency {v!r} — not in VALID_CURRENCIES")
        return v

    @model_validator(mode="after")
    def _at_least_one_field(self) -> "AgentSettingsBody":
        if (
            self.report_language is None
            and self.report_currency is None
            and self.email_sections is None
            and self.news_flash_enabled is None
            and self.cadence is None
        ):
            raise ValueError("at least one setting must be provided")
        return self


class AgentSettingsOut(AgentAccountOut):
    next_steps: list[str]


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


class AgentSessionOut(BaseModel):
    id: UUID
    browser: str | None
    os: str | None
    signed_in_at: datetime
    last_seen_at: datetime
    remembered: bool
