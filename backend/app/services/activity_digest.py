"""Daily owner digest of visitor activity, Web conversion and Agent usage (#973)."""

from __future__ import annotations

import ipaddress
from collections import defaultdict
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.timezones import ET, today_et
from app.models.api_audit_log import ApiAuditLog
from app.models.user import User
from app.models.user_activity import UserActivity
from app.services.user_activity import normalize_visitor_id

MONITOR_MARKER = "PortfoniaSEOMonitor"

# Matches tools/seo_monitor/seo_monitor/access_log.py verbatim.
CRAWLERS: tuple[str, ...] = (
    "OAI-SearchBot",
    "ChatGPT-User",
    "GPTBot",
    "Claude-SearchBot",
    "Claude-User",
    "ClaudeBot",
    "Perplexity-User",
    "PerplexityBot",
    "Googlebot",
    "bingbot",
    "Applebot",
    "CCBot",
    "Bytespider",
    "meta-externalagent",
    "Amazonbot",
)

_WEB_SPLIT_GAP = timedelta(minutes=30)
_DIRECT_SOURCE = "Direct/unknown"
_LOCALE_PREFIXES = ("/es", "/zh-Hans", "/zh-Hant")


@dataclass(frozen=True)
class SourceConversion:
    source: str
    eligible: int
    converted: int

    @property
    def rate_text(self) -> str:
        return format_rate(self.converted, self.eligible)


@dataclass(frozen=True)
class ConversionSummary:
    eligible: int
    converted: int
    by_source: tuple[SourceConversion, ...]

    @property
    def rate_text(self) -> str:
        return format_rate(self.converted, self.eligible)


@dataclass(frozen=True)
class WindowMetrics:
    start_utc: datetime
    end_utc: datetime
    distinct_ips_overall: int
    suspected_crawler_ips: int
    likely_human_web_ips: int
    signed_out_ips: int
    signup_page_ips: int
    new_web_accounts: int
    new_agent_accounts: int
    active_existing_accounts: int
    total_active_accounts: int
    web_active_accounts: int
    agent_active_accounts: int
    web_page_views: int
    agent_calls: int
    conversion: ConversionSummary


@dataclass(frozen=True)
class ActivityDetailRow:
    identity: str
    masked_ip: str
    channel: str
    first_at_et: datetime
    span_seconds: int
    count: int


@dataclass(frozen=True)
class DailyActivityDigest:
    anchor_et: datetime
    current: WindowMetrics
    previous: WindowMetrics
    detail_rows: tuple[ActivityDetailRow, ...]


def crawler_family(user_agent: str | None) -> str | None:
    if not user_agent:
        return None
    lowered = user_agent.lower()
    for token in CRAWLERS:
        if token.lower() in lowered:
            return token
    return None


def mask_email(email: str | None) -> str:
    if not email:
        return "unknown"
    local, sep, domain = email.partition("@")
    if not sep:
        return email if len(email) <= 6 else f"{email[:3]}***{email[-3:]}"
    if len(local) <= 6:
        return f"{local}@{domain}"
    return f"{local[:3]}***{local[-3:]}@{domain}"


def mask_ip(raw_ip: str | None) -> str:
    ip = _valid_ip(raw_ip)
    if ip is None:
        return "unknown"
    try:
        addr = ipaddress.ip_address(ip)
    except ValueError:
        return "unknown"
    if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped is not None:
        addr = addr.ipv4_mapped
    if isinstance(addr, ipaddress.IPv4Address):
        parts = str(addr).split(".")
        return f"{parts[0]}.{parts[1]}.*.{parts[3]}"
    net = ipaddress.IPv6Network((addr, 64), strict=False)
    prefix_groups = net.network_address.exploded.split(":")[:4]
    return ":".join(group.lstrip("0") or "0" for group in prefix_groups) + "::*"


def format_rate(converted: int, eligible: int) -> str:
    if eligible <= 0:
        return "N/A"
    pct = (converted / eligible) * 100.0
    text = f"{pct:.2f}".rstrip("0").rstrip(".")
    return f"{text}%"


def format_span(seconds: int) -> str:
    total = max(0, int(seconds))
    hours, rem = divmod(total, 3600)
    minutes, secs = divmod(rem, 60)
    if hours > 0:
        return f"{hours}h {minutes}m" if minutes else f"{hours}h"
    if minutes > 0:
        return f"{minutes}m"
    if secs > 0:
        return f"{secs}s"
    return "0m"


def _valid_ip(raw_ip: str | None) -> str | None:
    if not raw_ip:
        return None
    stripped = raw_ip.strip()
    if not stripped or stripped.lower() == "unknown":
        return None
    return stripped


def _normalize_path(raw: object) -> str:
    if not isinstance(raw, str):
        return ""
    value = raw.strip()
    if len(value) > 1 and value.endswith("/"):
        value = value[:-1]
    for prefix in _LOCALE_PREFIXES:
        if value == prefix:
            return "/"
        if value.startswith(f"{prefix}/"):
            return value[len(prefix) :]
    return value


def _detail_str(detail: dict[str, object], key: str) -> str | None:
    value = detail.get(key)
    return value if isinstance(value, str) and value else None


def _is_agent_signup_marker(row: UserActivity) -> bool:
    return row.event == "token" and _detail_str(row.detail, "source") == "agent_signup"


def _is_excluded_activity(row: UserActivity) -> bool:
    if row.event == "admin_call":
        return True
    if row.event == "subscription" and _detail_str(row.detail, "source") == "system":
        return True
    if row.event == "email" and (
        row.user_id is None or _detail_str(row.detail, "purpose") == "ops_manual"
    ):
        return True
    return bool(row.event == "public_page" and row.user_agent and MONITOR_MARKER in row.user_agent)


def _is_agent_side_effect_activity(row: UserActivity) -> bool:
    if _is_agent_signup_marker(row):
        return True
    return row.event in ("subscription", "holdings_change") and (
        _detail_str(row.detail, "source") == "agent"
    )


def _compute_window(
    start_utc: datetime,
    end_utc: datetime,
    activities: list[UserActivity],
    audits: list[ApiAuditLog],
    users: dict[UUID, User],
    *,
    collect_detail: bool,
) -> tuple[WindowMetrics, tuple[ActivityDetailRow, ...]]:
    overall_ips: set[str] = set()
    crawler_ips: set[str] = set()
    human_web_ips: set[str] = set()
    signed_out_ips: set[str] = set()
    signup_page_ips: set[str] = set()

    new_web_accounts: set[UUID] = set()
    new_agent_accounts: set[UUID] = set()
    web_active_accounts: set[UUID] = set()
    agent_active_accounts: set[UUID] = set()

    web_page_views = 0
    agent_calls = 0

    # Visitor conversion tracking within this window.
    visitor_first_visit: dict[str, tuple[datetime, int, str]] = {}
    visitor_web_signups: dict[str, list[tuple[datetime, int]]] = defaultdict(list)
    visitor_existing_logins: set[str] = set()
    login_rows_with_visitor: list[tuple[str, UUID]] = []

    # Detail grouping: (identity_key, raw_ip, channel) -> list[(occurred_at, display_identity)]
    detail_buckets: dict[tuple[tuple[str, str], str | None, str], list[tuple[datetime, str]]] = (
        defaultdict(list)
    )

    for row in activities:
        if _is_excluded_activity(row):
            continue

        ip = _valid_ip(row.client_ip)
        occurred_utc = row.occurred_at.astimezone(UTC)

        if _is_agent_signup_marker(row):
            if row.user_id is not None:
                new_agent_accounts.add(row.user_id)
            continue

        if _is_agent_side_effect_activity(row):
            continue

        if row.event == "public_page":
            family = crawler_family(row.user_agent)
            if ip is not None:
                overall_ips.add(ip)
            if family is not None:
                if ip is not None:
                    crawler_ips.add(ip)
                if collect_detail:
                    detail_buckets[(("crawler", family), ip, "Crawler")].append(
                        (occurred_utc, f"crawler:{family}")
                    )
                continue

            web_page_views += 1
            if ip is not None:
                human_web_ips.add(ip)
                signed_out_ips.add(ip)
                if _normalize_path(row.detail.get("path")) == "/signup":
                    signup_page_ips.add(ip)

            vid = normalize_visitor_id(_detail_str(row.detail, "visitor_id"))
            if vid is not None:
                source = _detail_str(row.detail, "source") or _DIRECT_SOURCE
                prev = visitor_first_visit.get(vid)
                if prev is None or (occurred_utc, row.id) < (prev[0], prev[1]):
                    visitor_first_visit[vid] = (occurred_utc, row.id, source)

            if collect_detail:
                id_key = ("visitor", vid) if vid is not None else ("anonymous", "")
                detail_buckets[(id_key, ip, "Web")].append((occurred_utc, "anonymous"))
            continue

        # Signed-in / account-bound user-initiated Web activity.
        if row.user_id is None:
            continue

        if ip is not None:
            overall_ips.add(ip)
            human_web_ips.add(ip)

        web_active_accounts.add(row.user_id)

        if row.event == "web_signup":
            new_web_accounts.add(row.user_id)
            vid = normalize_visitor_id(_detail_str(row.detail, "visitor_id"))
            if vid is not None:
                visitor_web_signups[vid].append((occurred_utc, row.id))
        elif row.event == "login":
            vid = normalize_visitor_id(_detail_str(row.detail, "visitor_id"))
            if vid is not None:
                login_rows_with_visitor.append((vid, row.user_id))
        elif row.event == "page_view":
            web_page_views += 1
            if ip is not None and _normalize_path(row.detail.get("path")) == "/signup":
                signup_page_ips.add(ip)

        if collect_detail:
            user = users.get(row.user_id)
            display = mask_email(user.email if user is not None else None)
            detail_buckets[(("user", str(row.user_id)), ip, "Web")].append((occurred_utc, display))

    for audit in audits:
        agent_calls += 1
        ip = _valid_ip(audit.client_ip)
        occurred_utc = audit.occurred_at.astimezone(UTC)
        if ip is not None:
            overall_ips.add(ip)
        if audit.user_id is not None and 200 <= audit.status_code < 300:
            agent_active_accounts.add(audit.user_id)
        if collect_detail:
            if audit.user_id is not None:
                user = users.get(audit.user_id)
                display = mask_email(user.email if user is not None else None)
                id_key = ("user", str(audit.user_id))
            else:
                display = "anonymous"
                id_key = ("agent_unauth", "")
            detail_buckets[(id_key, ip, "Agent")].append((occurred_utc, display))

    # Disqualify visitors who signed into a pre-existing account in this window.
    for vid, uid in login_rows_with_visitor:
        if uid in new_web_accounts or uid in new_agent_accounts:
            continue
        user = users.get(uid)
        if user is None or user.created_at.astimezone(UTC) < start_utc:
            visitor_existing_logins.add(vid)

    source_eligible: dict[str, int] = defaultdict(int)
    source_converted: dict[str, int] = defaultdict(int)
    total_eligible = 0
    total_converted = 0

    for vid, (first_at, first_id, source) in visitor_first_visit.items():
        if vid in visitor_existing_logins:
            continue
        total_eligible += 1
        source_eligible[source] += 1
        signups = visitor_web_signups.get(vid, ())
        if any((s_at, s_id) >= (first_at, first_id) for s_at, s_id in signups):
            total_converted += 1
            source_converted[source] += 1

    by_source = tuple(
        SourceConversion(
            source=src,
            eligible=source_eligible[src],
            converted=source_converted[src],
        )
        for src in sorted(source_eligible, key=lambda s: (-source_eligible[s], s))
    )

    total_active_set = web_active_accounts | agent_active_accounts
    active_existing = sum(
        1
        for uid in total_active_set
        if uid not in new_web_accounts
        and uid not in new_agent_accounts
        and (users.get(uid) is not None and users[uid].created_at.astimezone(UTC) < start_utc)
    )

    detail_rows: list[ActivityDetailRow] = []
    if collect_detail:
        for (_, raw_ip, channel), entries in detail_buckets.items():
            entries.sort(key=lambda item: item[0])
            masked = mask_ip(raw_ip)
            display = entries[0][1]
            if channel == "Agent":
                first_ts = entries[0][0]
                last_ts = entries[-1][0]
                detail_rows.append(
                    ActivityDetailRow(
                        identity=display,
                        masked_ip=masked,
                        channel=channel,
                        first_at_et=first_ts.astimezone(ET),
                        span_seconds=int((last_ts - first_ts).total_seconds()),
                        count=len(entries),
                    )
                )
                continue

            # Web / Crawler: split at gaps >= 30 minutes.
            group_start = entries[0][0]
            group_last = entries[0][0]
            group_count = 1
            for ts, _ in entries[1:]:
                if ts - group_last >= _WEB_SPLIT_GAP:
                    detail_rows.append(
                        ActivityDetailRow(
                            identity=display,
                            masked_ip=masked,
                            channel=channel,
                            first_at_et=group_start.astimezone(ET),
                            span_seconds=int((group_last - group_start).total_seconds()),
                            count=group_count,
                        )
                    )
                    group_start = ts
                    group_last = ts
                    group_count = 1
                else:
                    group_last = ts
                    group_count += 1
            detail_rows.append(
                ActivityDetailRow(
                    identity=display,
                    masked_ip=masked,
                    channel=channel,
                    first_at_et=group_start.astimezone(ET),
                    span_seconds=int((group_last - group_start).total_seconds()),
                    count=group_count,
                )
            )
        detail_rows.sort(key=lambda r: (r.first_at_et, r.channel, r.identity, r.masked_ip))

    metrics = WindowMetrics(
        start_utc=start_utc,
        end_utc=end_utc,
        distinct_ips_overall=len(overall_ips),
        suspected_crawler_ips=len(crawler_ips),
        likely_human_web_ips=len(human_web_ips),
        signed_out_ips=len(signed_out_ips),
        signup_page_ips=len(signup_page_ips),
        new_web_accounts=len(new_web_accounts),
        new_agent_accounts=len(new_agent_accounts),
        active_existing_accounts=active_existing,
        total_active_accounts=len(total_active_set),
        web_active_accounts=len(web_active_accounts),
        agent_active_accounts=len(agent_active_accounts),
        web_page_views=web_page_views,
        agent_calls=agent_calls,
        conversion=ConversionSummary(
            eligible=total_eligible,
            converted=total_converted,
            by_source=by_source,
        ),
    )
    return metrics, tuple(detail_rows)


def build_daily_activity_digest(
    session: Session, *, anchor: datetime | None = None
) -> DailyActivityDigest:
    if anchor is None:
        today = today_et()
        anchor_et = datetime(today.year, today.month, today.day, 8, 0, tzinfo=ET)
    else:
        anchor_et = anchor.astimezone(ET)

    curr_end = anchor_et.astimezone(UTC)
    curr_start = curr_end - timedelta(hours=24)
    prev_start = curr_end - timedelta(hours=48)

    all_activities = list(
        session.scalars(
            select(UserActivity)
            .where(UserActivity.occurred_at >= prev_start, UserActivity.occurred_at < curr_end)
            .order_by(UserActivity.occurred_at.asc(), UserActivity.id.asc())
        ).all()
    )
    all_audits = list(
        session.scalars(
            select(ApiAuditLog)
            .where(ApiAuditLog.occurred_at >= prev_start, ApiAuditLog.occurred_at < curr_end)
            .order_by(ApiAuditLog.occurred_at.asc(), ApiAuditLog.id.asc())
        ).all()
    )

    user_ids: set[UUID] = {
        *(row.user_id for row in all_activities if row.user_id is not None),
        *(audit.user_id for audit in all_audits if audit.user_id is not None),
    }
    users: dict[UUID, User] = {}
    if user_ids:
        for user in session.scalars(select(User).where(User.id.in_(user_ids))).all():
            users[user.id] = user

    prev_activities = [r for r in all_activities if r.occurred_at.astimezone(UTC) < curr_start]
    curr_activities = [r for r in all_activities if r.occurred_at.astimezone(UTC) >= curr_start]
    prev_audits = [a for a in all_audits if a.occurred_at.astimezone(UTC) < curr_start]
    curr_audits = [a for a in all_audits if a.occurred_at.astimezone(UTC) >= curr_start]

    previous, _ = _compute_window(
        prev_start, curr_start, prev_activities, prev_audits, users, collect_detail=False
    )
    current, detail_rows = _compute_window(
        curr_start, curr_end, curr_activities, curr_audits, users, collect_detail=True
    )
    return DailyActivityDigest(
        anchor_et=anchor_et,
        current=current,
        previous=previous,
        detail_rows=detail_rows,
    )


def _fmt_et(dt: datetime) -> str:
    return dt.astimezone(ET).strftime("%Y-%m-%d %H:%M ET")


def _compare_line(label: str, curr: int, prev: int) -> str:
    delta = curr - prev
    sign = "+" if delta > 0 else ""
    return f"- {label}: {curr} (prev 24h: {prev}, delta: {sign}{delta})"


def render_daily_activity_digest(digest: DailyActivityDigest) -> tuple[str, str]:
    curr = digest.current
    prev = digest.previous
    date_label = digest.anchor_et.date().isoformat()
    subject = f"Portfonia daily activity — {date_label} 08:00 ET"

    summary_lines = [
        _compare_line("Distinct IPs overall", curr.distinct_ips_overall, prev.distinct_ips_overall),
        _compare_line(
            "Suspected crawler IPs", curr.suspected_crawler_ips, prev.suspected_crawler_ips
        ),
        _compare_line("Likely human Web IPs", curr.likely_human_web_ips, prev.likely_human_web_ips),
        _compare_line("Signed-out IPs", curr.signed_out_ips, prev.signed_out_ips),
        _compare_line("Signup-page IPs", curr.signup_page_ips, prev.signup_page_ips),
        _compare_line("New Web accounts", curr.new_web_accounts, prev.new_web_accounts),
        _compare_line("New Agent accounts", curr.new_agent_accounts, prev.new_agent_accounts),
        _compare_line(
            "Active existing accounts",
            curr.active_existing_accounts,
            prev.active_existing_accounts,
        ),
        _compare_line(
            "Total active accounts", curr.total_active_accounts, prev.total_active_accounts
        ),
        _compare_line("Web active accounts", curr.web_active_accounts, prev.web_active_accounts),
        _compare_line(
            "Agent active accounts", curr.agent_active_accounts, prev.agent_active_accounts
        ),
        _compare_line("Web page views", curr.web_page_views, prev.web_page_views),
        _compare_line("Agent calls", curr.agent_calls, prev.agent_calls),
    ]

    conv_lines = [
        f"- Overall: {curr.conversion.converted} / {curr.conversion.eligible} "
        f"({curr.conversion.rate_text}) "
        f"[prev 24h: {prev.conversion.converted} / {prev.conversion.eligible} "
        f"({prev.conversion.rate_text})]"
    ]
    prev_by_source = {row.source: row for row in prev.conversion.by_source}
    all_sources = list(curr.conversion.by_source)
    seen = {row.source for row in all_sources}
    for row in prev.conversion.by_source:
        if row.source not in seen:
            all_sources.append(SourceConversion(source=row.source, eligible=0, converted=0))
    for row in all_sources:
        p = prev_by_source.get(row.source)
        prev_text = f"{p.converted} / {p.eligible} ({p.rate_text})" if p else "0 / 0 (N/A)"
        conv_lines.append(
            f"- {row.source}: {row.converted} / {row.eligible} ({row.rate_text}) "
            f"[prev 24h: {prev_text}]"
        )

    if digest.detail_rows:
        detail_lines = [
            f"- {r.identity} | IP {r.masked_ip} | {r.channel} | "
            f"first {_fmt_et(r.first_at_et)} | span {format_span(r.span_seconds)} | count {r.count}"
            for r in digest.detail_rows
        ]
    else:
        detail_lines = ["- none"]

    body = (
        f"Portfonia Daily Activity Report ({_fmt_et(digest.anchor_et)})\n"
        f"Current 24h: {_fmt_et(curr.start_utc)} to {_fmt_et(curr.end_utc)}\n"
        f"Previous 24h: {_fmt_et(prev.start_utc)} to {_fmt_et(prev.end_utc)}\n"
        "\n"
        "Summary:\n" + "\n".join(summary_lines) + "\n\n"
        "Web Signup Conversion (visitor-linked, excluding crawlers & existing-account logins):\n"
        + "\n".join(conv_lines)
        + "\n\n"
        "Current-Window Activity Detail:\n" + "\n".join(detail_lines)
    )
    return subject, body
