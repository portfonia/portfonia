"""Caller-scoped, cache-only report and intelligence projections (#652)."""

import re
from datetime import UTC, date, datetime, time, timedelta
from typing import Any, Literal
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core import timezones
from app.models.holding import Holding
from app.models.intel import IntelSlotRun, NewsInstrument
from app.models.news import News
from app.models.paid_intel import IntelArticle, IntelArticleLink
from app.models.report import Report
from app.schemas.agent import (
    AgentArticleOut,
    AgentHeadlineOut,
    AgentHoldingIntelOut,
    AgentIntelAccessOut,
    AgentIntelOut,
    AgentMacroOut,
    AgentMacroThemeOut,
    AgentReportJsonOut,
    AgentReportOut,
    AgentReportSectionOut,
    AgentReportsJsonOut,
    AgentReportsOut,
    ReportSectionKey,
)
from app.services.exa_search import OTHER_THEME
from app.services.instrument_symbols import InstrumentKey, intelligence_identifier
from app.services.intel_body import without_urls
from app.services.intel_records import headline_from_row
from app.services.macro_detector import detect_macro_signals
from app.services.news_fetcher import NewsItem
from app.services.report_sections import _forward_exposure, _reader_events
from app.services.window_data import macro_news_items

_REPORT_TYPES: dict[str, Literal["daily", "mwf", "weekly", "manual", "other"]] = {
    "daily_close": "daily",
    "after_close": "mwf",
    "weekend_snapshot": "weekly",
    "manual": "manual",
}
_AVAILABLE = ("success", "skipped")
_SECTION_ORDER: tuple[ReportSectionKey, ...] = (
    "portfolio",
    "macro",
    "calendar",
    "holdings",
    "exposure",
)
_MARKER_TO_KEY: dict[str, ReportSectionKey] = {
    "1": "portfolio",
    "2": "macro",
    "2.5": "calendar",
    "3": "holdings",
    "4": "exposure",
}
_SECTION_HEADING_RE = re.compile(r"^#{1,6}\s+§(1|2\.5|2|3|4)(?![\d.])(.*)$")
_CONCENTRATION_KEYS = (
    "top_holding_name",
    "top_holding_ratio",
    "top_holding_asset_class",
    "top3_ratio",
    "top_asset_class_name",
    "top_asset_class_ratio",
    "single_holding_watch",
    "single_holding_high",
    "top3_watch",
    "asset_class_watch",
    "asset_class_high",
)


def _parse_sections(sections: str | None) -> set[ReportSectionKey] | None:
    if sections is None:
        return None
    parts = [p.strip() for p in sections.split(",")]
    accepted = ", ".join(_SECTION_ORDER)
    if any(not p for p in parts):
        raise HTTPException(422, f"sections cannot contain blank keys; accepted keys: {accepted}")
    unknown = [p for p in parts if p not in _SECTION_ORDER]
    if unknown:
        raise HTTPException(
            422,
            f"unknown section(s): {', '.join(unknown)}; accepted keys: {accepted}",
        )
    return {p for p in parts if p in _SECTION_ORDER}


def _split_report_md(
    report_md: str,
) -> tuple[str, list[tuple[ReportSectionKey, str, str]], str, str]:
    lines = report_md.splitlines()
    last_rule = -1
    for i, line in enumerate(lines):
        if line == "---":
            last_rule = i
    if last_rule != -1:
        body_lines = lines[:last_rule]
        footer_with_rule = "\n".join(lines[last_rule:])
        disclaimer = "\n".join(lines[last_rule + 1 :]).strip()
    else:
        body_lines = lines
        footer_with_rule = ""
        disclaimer = ""

    preamble_lines: list[str] = []
    sections: list[tuple[ReportSectionKey, str, str]] = []
    cur_key: ReportSectionKey | None = None
    cur_lines: list[str] = []
    for line in body_lines:
        match = _SECTION_HEADING_RE.match(line)
        if match:
            if cur_key is not None:
                sections.append((cur_key, cur_lines[0], "\n".join(cur_lines[1:])))
            cur_key = _MARKER_TO_KEY[match.group(1)]
            cur_lines = [line]
        elif cur_key is None:
            preamble_lines.append(line)
        else:
            cur_lines.append(line)
    if cur_key is not None:
        sections.append((cur_key, cur_lines[0], "\n".join(cur_lines[1:])))
    return "\n".join(preamble_lines).rstrip(), sections, footer_with_rule, disclaimer


def _filter_report_md(report_md: str, selected: set[ReportSectionKey]) -> str:
    preamble, sections, footer_with_rule, _ = _split_report_md(report_md)
    parts: list[str] = []
    if preamble:
        parts.append(preamble)
    for key, heading, body in sections:
        if key in selected:
            block = f"{heading}\n{body}".rstrip() if body else heading
            parts.append(block)
    if footer_with_rule:
        parts.append(footer_with_rule)
    return "\n\n".join(parts)


def _section_data(key: ReportSectionKey, inputs: dict[str, Any] | None) -> dict[str, Any] | None:
    if inputs is None or key in ("macro", "holdings"):
        return None
    ps_raw = inputs.get("portfolio_summary")
    ps = ps_raw if isinstance(ps_raw, dict) else {}
    if key == "portfolio":
        total_value = ps.get("total_base")
        holdings_raw = ps.get("holdings")
        holdings_out: list[dict[str, Any]] = []
        if isinstance(holdings_raw, list):
            for h in holdings_raw:
                if not isinstance(h, dict):
                    continue
                value_base = h.get("market_value_base")
                if value_base is None:
                    weight: float | None = None
                elif total_value is None or total_value == 0:
                    weight = 0.0
                else:
                    weight = float(value_base) / float(total_value)
                holdings_out.append(
                    {
                        "name": h.get("name"),
                        "ticker": h.get("ticker"),
                        "fund_code": h.get("fund_code"),
                        "market": h.get("market"),
                        "broker": h.get("broker"),
                        "asset_type": h.get("asset_type"),
                        "asset_class": h.get("asset_class"),
                        "currency": h.get("currency"),
                        "value": h.get("market_value"),
                        "value_base": value_base,
                        "weight": weight,
                        "price_as_of": h.get("price_as_of"),
                        "watch_tier": h.get("watch_tier"),
                    }
                )
        return {
            "base_currency": ps.get("base_currency"),
            "total_value": total_value,
            "fx_rates_as_of": dict(ps["fx_rates_as_of"])
            if isinstance(ps.get("fx_rates_as_of"), dict)
            else {},
            "by_market": dict(ps["by_market"]) if isinstance(ps.get("by_market"), dict) else {},
            "by_currency": dict(ps["by_currency"])
            if isinstance(ps.get("by_currency"), dict)
            else {},
            "by_asset_class": dict(ps["by_asset_class"])
            if isinstance(ps.get("by_asset_class"), dict)
            else {},
            "holdings": holdings_out,
        }
    if key == "calendar":
        events_raw = inputs.get("forward_events")
        events_in = events_raw if isinstance(events_raw, list) else []
        holdings_raw = ps.get("holdings")
        holdings_in = holdings_raw if isinstance(holdings_raw, list) else []
        links_raw = inputs.get("leverage_links")
        links_in = links_raw if isinstance(links_raw, dict) else None
        filtered = _reader_events(events_in, holdings_in, links_in)
        events_out = []
        for e in filtered:
            exposed, _ = _forward_exposure(e, holdings_in, links_in)
            sched = e.get("scheduled_date")
            events_out.append(
                {
                    "date": str(sched)[:10] if sched is not None else None,
                    "type": e.get("event_type"),
                    "name": e.get("name"),
                    "ticker": e.get("ticker"),
                    "exposed_holdings": exposed,
                }
            )
        return {"events": events_out}
    # key == "exposure"
    conc_raw = ps.get("concentration")
    concentration = (
        {k: conc_raw.get(k) for k in _CONCENTRATION_KEYS} if isinstance(conc_raw, dict) else None
    )
    anomalies_raw = inputs.get("price_anomalies")
    price_moves = []
    if isinstance(anomalies_raw, list):
        for a in anomalies_raw:
            if not isinstance(a, dict):
                continue
            constituents_raw = a.get("constituents")
            constituents = (
                [
                    {
                        "name": c.get("name"),
                        "identifier": c.get("identifier"),
                        "pct_change": c.get("pct_change"),
                    }
                    for c in constituents_raw
                    if isinstance(c, dict)
                ]
                if isinstance(constituents_raw, list)
                else []
            )
            price_moves.append(
                {
                    "name": a.get("name"),
                    "identifier": a.get("identifier"),
                    "market": a.get("market"),
                    "theme": a.get("theme"),
                    "window_net_pct": a.get("window_net_pct"),
                    "d3_pct": a.get("d3_pct"),
                    "d5_pct": a.get("d5_pct"),
                    "max_day_pct": a.get("max_day_pct"),
                    "max_day_date": a.get("max_day_date"),
                    "prev_close": a.get("prev_close"),
                    "day_open": a.get("day_open"),
                    "day_high": a.get("day_high"),
                    "day_low": a.get("day_low"),
                    "day_close": a.get("day_close"),
                    "after_hours": a.get("after_hours"),
                    "trigger": a.get("trigger"),
                    "constituents": constituents,
                }
            )
    return {
        "base_currency": ps.get("base_currency"),
        "concentration": concentration,
        "by_currency": dict(ps["by_currency"]) if isinstance(ps.get("by_currency"), dict) else {},
        "price_moves": price_moves,
    }


def _heading_title(heading_line: str) -> str:
    match = _SECTION_HEADING_RE.match(heading_line)
    return match.group(2).strip() if match else heading_line.strip()


def pull_reports(
    session: Session,
    user_id: UUID,
    start: date,
    end: date,
    *,
    sections: str | None = None,
    output_format: Literal["markdown", "json"] = "markdown",
) -> AgentReportsOut | AgentReportsJsonOut:
    if start > end or end > timezones.today_et():
        raise HTTPException(422, "start must not be after end; end must not be after today ET")
    selected = _parse_sections(sections)
    query = select(Report).where(
        Report.user_id == user_id,
        Report.report_date >= start,
        Report.report_date <= end,
        Report.status.in_(_AVAILABLE),
    )
    total = session.scalar(select(func.count()).select_from(query.subquery())) or 0
    rows = session.scalars(
        query.order_by(Report.report_date.desc(), Report.created_at.desc()).limit(5)
    )
    if output_format == "json":
        json_items: list[AgentReportJsonOut] = []
        for r in rows:
            if r.report_md is None:
                preamble = ""
                parsed_sections: list[AgentReportSectionOut] = []
                disclaimer = ""
            else:
                preamble, raw_sections, _, disclaimer = _split_report_md(r.report_md)
                inputs = r.report_inputs if isinstance(r.report_inputs, dict) else None
                parsed_sections = [
                    AgentReportSectionOut(
                        key=key,
                        title=_heading_title(heading),
                        markdown=body.strip(),
                        data=_section_data(key, inputs),
                    )
                    for key, heading, body in raw_sections
                    if selected is None or key in selected
                ]
            json_items.append(
                AgentReportJsonOut(
                    id=r.id,
                    report_date=r.report_date,
                    type=_REPORT_TYPES.get(r.session_node, "other"),
                    status="skipped" if r.status == "skipped" else "success",
                    period_start=r.period_start,
                    period_end=r.period_end,
                    generated_at=r.generated_at,
                    preamble=preamble,
                    sections=parsed_sections,
                    disclaimer=disclaimer,
                )
            )
        return AgentReportsJsonOut(
            start=start, end=end, total_in_range=total, truncated=total > 5, items=json_items
        )
    items = [
        AgentReportOut(
            id=r.id,
            report_date=r.report_date,
            type=_REPORT_TYPES.get(r.session_node, "other"),
            status="skipped" if r.status == "skipped" else "success",
            period_start=r.period_start,
            period_end=r.period_end,
            generated_at=r.generated_at,
            report_md=(
                _filter_report_md(r.report_md, selected)
                if selected is not None and r.report_md is not None
                else r.report_md
            ),
        )
        for r in rows
    ]
    return AgentReportsOut(
        start=start, end=end, total_in_range=total, truncated=total > 5, items=items
    )


def pull_intel(
    session: Session,
    user_id: UUID,
    day: date | None,
    *,
    since: datetime | None,
    full: bool,
    access: AgentIntelAccessOut,
) -> AgentIntelOut:
    if (day is None) == (since is None):
        raise HTTPException(422, "provide exactly one of date or since")
    today = timezones.today_et()
    next_since = None
    has_more = None
    if day is not None:
        if not today - timedelta(days=6) <= day <= today:
            raise HTTPException(422, "date must be within the last 7 days including today ET")
        start = datetime.combine(day, time.min, tzinfo=timezones.ET)
        end = datetime.combine(day + timedelta(days=1), time.min, tzinfo=timezones.ET)
        report_day = day
    else:
        assert since is not None
        if since.utcoffset() is None:
            raise HTTPException(422, "since must include a UTC offset")
        since = since.astimezone(timezones.ET)
        now = datetime.now(tz=timezones.ET).astimezone(UTC)
        floor = datetime.combine(today - timedelta(days=6), time.min, tzinfo=timezones.ET)
        start = since.astimezone(UTC)
        if start < floor.astimezone(UTC) or start > now:
            raise HTTPException(422, "since must be within the last 7 days and not in the future")
        margin = now - timedelta(minutes=5)
        end = max(start, min(start + timedelta(hours=24), margin))
        next_since = end.astimezone(timezones.ET)
        has_more = end < margin
        report_day = next_since.date()
    identifiers = list(
        dict.fromkeys(
            intelligence_identifier(InstrumentKey("ticker", h.ticker))
            for h in session.scalars(
                select(Holding).where(Holding.user_id == user_id).order_by(Holding.position)
            )
            if h.ticker
        )
    )
    seen_ids: set[UUID] = set()
    seen_keys: set[str] = set()

    def articles(
        *, identifier: str | None = None, theme: str | None = None
    ) -> list[AgentArticleOut]:
        if not full:
            return []
        owner = (
            IntelArticleLink.identifier == identifier
            if identifier is not None
            else IntelArticleLink.theme == theme
        )
        rows = session.scalars(
            select(IntelArticle)
            .join(IntelArticleLink, IntelArticleLink.article_id == IntelArticle.id)
            .join(IntelSlotRun, IntelSlotRun.id == IntelArticle.slot_run_id)
            .where(
                owner,
                IntelArticle.status == "accepted",
                IntelSlotRun.run_date == day
                if day is not None
                else (
                    (IntelSlotRun.finished_at >= start)
                    & (IntelSlotRun.finished_at < end)
                    & (IntelSlotRun.status != "running")
                ),
            )
            .order_by(IntelArticle.fetched_at.desc())
        )
        result = []
        for row in rows:
            if row.id in seen_ids or row.url_key in seen_keys:
                continue
            record = row.record or {}
            title, body = record.get("title"), record.get("body")
            if not isinstance(title, str) or not isinstance(body, str):
                continue
            published_at = record.get("published_at")
            result.append(
                AgentArticleOut(
                    title=title,
                    body=body,
                    published_at=published_at if isinstance(published_at, str) else None,
                )
            )
            seen_ids.add(row.id)
            seen_keys.add(row.url_key)
        return result

    def project_headline(headline: NewsItem) -> AgentHeadlineOut:
        return AgentHeadlineOut(
            title=without_urls(headline.title),
            published_at=headline.published_at,
            summary=without_urls(headline.summary)
            if full and headline.summary is not None
            else None,
        )

    holdings = []
    for identifier in identifiers:
        headlines = []
        for row in session.scalars(
            select(News)
            .join(NewsInstrument, NewsInstrument.news_id == News.id)
            .where(
                NewsInstrument.identifier == identifier,
                NewsInstrument.relation.is_(None),
                (News.published_at >= start) & (News.published_at < end)
                if day is not None
                else (NewsInstrument.created_at >= start) & (NewsInstrument.created_at < end),
            )
            .order_by(News.published_at.desc())
        ):
            headlines.append(project_headline(headline_from_row(row)))
        bodies = articles(identifier=identifier)
        if headlines or bodies:
            holdings.append(
                AgentHoldingIntelOut(identifier=identifier, headlines=headlines, articles=bodies)
            )

    report = session.scalar(
        select(Report)
        .where(
            Report.user_id == user_id,
            Report.report_date <= report_day,
            Report.status.in_(_AVAILABLE),
        )
        .order_by(Report.report_date.desc(), Report.created_at.desc())
        .limit(1)
    )
    pool_column = News.published_at if day is not None else News.created_at
    items = macro_news_items(
        session,
        [
            headline_from_row(row)
            for row in session.scalars(
                select(News)
                .where(News.origin == "pool", pool_column >= start, pool_column < end)
                .order_by(News.published_at.desc())
            )
        ],
    )
    detected = detect_macro_signals(items, max_articles_per_theme=max(len(items), 1)).hits
    theme_headlines = {
        hit.theme: [project_headline(item) for item in hit.articles] for hit in detected
    }
    if report is not None:
        signals = (report.report_inputs or {}).get("macro_signals", {})
        hits = signals.get("hits", []) if isinstance(signals, dict) else []
        themes = (
            list(
                dict.fromkeys(
                    hit["theme"]
                    for hit in hits
                    if isinstance(hit, dict) and isinstance(hit.get("theme"), str) and hit["theme"]
                )
            )
            if isinstance(hits, list)
            else []
        )
        source_report_id = report.id
        source_report_date = report.report_date
    else:
        themes = list(dict.fromkeys(hit.theme for hit in detected if hit.theme))
        source_report_id = None
        source_report_date = None
    macro = AgentMacroOut(
        source_report_id=source_report_id,
        source_report_date=source_report_date,
        themes=[
            AgentMacroThemeOut(
                theme=theme,
                headlines=theme_headlines.get(theme, []),
                articles=articles(theme=theme),
            )
            for theme in themes
        ],
    )
    return AgentIntelOut(
        detail="full" if full else "headlines",
        date=day,
        since=since,
        next_since=next_since,
        has_more=has_more,
        holdings=holdings,
        macro=macro,
        other=articles(theme=OTHER_THEME) if full else [],
        access=access,
    )
