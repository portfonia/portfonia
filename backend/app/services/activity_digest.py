"""Daily owner digest of visitor activity, Web conversion and Agent usage (#973)."""

from __future__ import annotations

import ipaddress
from datetime import UTC, datetime, timedelta

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.core.timezones import ET, today_et

_EV_CTE = """
WITH scanner_ips AS (
  SELECT client_ip AS ip
  FROM api_audit_log
  WHERE occurred_at >= :start AND occurred_at < :end
    AND user_id IS NULL
    AND NULLIF(client_ip, 'unknown') IS NOT NULL
  GROUP BY client_ip
  HAVING COUNT(DISTINCT endpoint) >= 10
),
ev AS (
  SELECT
    occurred_at AS at,
    id,
    user_id,
    client_ip AS ip,
    event,
    CASE
      WHEN detail->>'crawler' IS NOT NULL THEN 'Crawler'
      WHEN detail->>'source' = 'agent_signup' THEN 'Signup'
      WHEN user_id IS NULL AND client_ip IN (SELECT ip FROM scanner_ips) THEN 'Scanner'
      ELSE 'Web'
    END AS ch,
    detail->>'path' AS path,
    detail->>'source' AS source,
    detail->>'crawler' AS crawler,
    detail->>'visitor_id' AS visitor,
    (user_id IS NOT NULL AND detail->>'source' IS DISTINCT FROM 'agent_signup') AS active,
    CASE
      WHEN detail->>'crawler' IS NOT NULL THEN 'c:' || (detail->>'crawler')
      WHEN user_id IS NOT NULL THEN 'u:' || user_id::text
      WHEN detail->>'source' IS DISTINCT FROM 'agent_signup'
        AND client_ip IN (SELECT ip FROM scanner_ips) THEN 'scanner'
      ELSE COALESCE('v:' || (detail->>'visitor_id'), 'a:Web')
    END AS k,
    CASE
      WHEN detail->>'crawler' IS NOT NULL THEN 'crawler:' || (detail->>'crawler')
      WHEN user_id IS NULL
        AND detail->>'source' IS DISTINCT FROM 'agent_signup'
        AND client_ip IN (SELECT ip FROM scanner_ips) THEN 'scanner'
      WHEN user_id IS NULL THEN 'anonymous'
    END AS label
  FROM user_activity
  WHERE occurred_at >= :start AND occurred_at < :end
    AND (event = 'public_page' OR user_id IS NOT NULL)
    AND event <> 'holdings_change'
    AND COALESCE(detail->>'source', '') NOT IN ('system', 'agent')
  UNION ALL
  SELECT
    occurred_at,
    id,
    user_id,
    NULLIF(client_ip, 'unknown'),
    'api_call',
    CASE
      WHEN user_id IS NULL AND NULLIF(client_ip, 'unknown') IN (SELECT ip FROM scanner_ips)
        THEN 'Scanner'
      ELSE 'Agent'
    END,
    endpoint,
    NULL,
    NULL,
    NULL,
    (user_id IS NOT NULL AND status_code BETWEEN 200 AND 299),
    CASE
      WHEN user_id IS NULL AND NULLIF(client_ip, 'unknown') IN (SELECT ip FROM scanner_ips)
        THEN 'scanner'
      ELSE COALESCE('u:' || user_id::text, 'a:Agent')
    END,
    CASE
      WHEN user_id IS NULL AND NULLIF(client_ip, 'unknown') IN (SELECT ip FROM scanner_ips)
        THEN 'scanner'
      WHEN user_id IS NULL THEN 'anonymous'
    END
  FROM api_audit_log
  WHERE occurred_at >= :start AND occurred_at < :end
)
"""

_SUMMARY_SQL = text(
    _EV_CTE
    + """
SELECT
  COUNT(DISTINCT ev.ip) FILTER (WHERE ev.ch <> 'Signup') AS distinct_ips_overall,
  COUNT(DISTINCT ev.ip) FILTER (WHERE ev.ch = 'Crawler') AS suspected_crawler_ips,
  COUNT(DISTINCT ev.ip) FILTER (WHERE ev.ch = 'Scanner') AS suspected_scanner_ips,
  COUNT(DISTINCT ev.ip) FILTER (WHERE ev.ch = 'Web') AS likely_human_web_ips,
  COUNT(DISTINCT ev.ip) FILTER (
    WHERE ev.event = 'public_page' AND ev.ch = 'Web'
  ) AS signed_out_ips,
  COUNT(DISTINCT ev.ip) FILTER (
    WHERE ev.ch = 'Web' AND ev.path = '/signup'
  ) AS signup_page_ips,
  COUNT(DISTINCT ev.user_id) FILTER (WHERE ev.event = 'web_signup') AS new_web_accounts,
  COUNT(DISTINCT ev.user_id) FILTER (WHERE ev.ch = 'Signup') AS new_agent_accounts,
  COUNT(DISTINCT ev.user_id) FILTER (
    WHERE ev.active AND u.created_at < :start
  ) AS active_existing_accounts,
  COUNT(DISTINCT ev.user_id) FILTER (WHERE ev.active) AS total_active_accounts,
  COUNT(DISTINCT ev.user_id) FILTER (
    WHERE ev.active AND ev.ch = 'Web'
  ) AS web_active_accounts,
  COUNT(DISTINCT ev.user_id) FILTER (
    WHERE ev.active AND ev.ch = 'Agent'
  ) AS agent_active_accounts,
  COUNT(*) FILTER (
    WHERE (ev.event = 'public_page' AND ev.ch = 'Web') OR ev.event = 'page_view'
  ) AS web_page_views,
  COUNT(*) FILTER (WHERE ev.event = 'api_call' AND ev.user_id IS NOT NULL) AS agent_account_calls,
  COUNT(*) FILTER (WHERE ev.event = 'api_call' AND ev.user_id IS NULL) AS anonymous_agent_calls
FROM ev
LEFT JOIN users u ON u.id = ev.user_id
"""
)

_CONV_SQL = text(
    _EV_CTE
    + """
, per_v AS (
  SELECT
    visitor,
    (ARRAY_AGG(COALESCE(NULLIF(source, ''), 'Direct/unknown') ORDER BY at, id)
      FILTER (WHERE event = 'public_page' AND ch = 'Web'))[1] AS source,
    MIN(at) FILTER (WHERE event = 'public_page' AND ch = 'Web') AS first_at,
    MAX(at) FILTER (WHERE event = 'web_signup') AS signup_at,
    ARRAY_AGG(DISTINCT user_id) FILTER (WHERE event = 'login') AS logins,
    ARRAY_AGG(DISTINCT user_id) FILTER (WHERE event = 'web_signup') AS signups
  FROM ev
  WHERE visitor IS NOT NULL
  GROUP BY visitor
)
SELECT
  source,
  COUNT(*) AS eligible,
  COUNT(*) FILTER (WHERE signup_at >= first_at) AS converted
FROM per_v
WHERE first_at IS NOT NULL AND COALESCE(logins <@ signups, logins IS NULL)
GROUP BY source
ORDER BY eligible DESC, source ASC
"""
)

_DETAIL_SQL = text(
    _EV_CTE
    + """
, flagged AS (
  SELECT
    ev.at,
    ev.id,
    ev.ip,
    ev.ch,
    ev.k,
    ev.label,
    u.email,
    CASE
      WHEN ev.ch IN ('Agent', 'Scanner') THEN 0
      WHEN ev.at - LAG(ev.at) OVER (
        PARTITION BY ev.k, ev.ip, ev.ch ORDER BY ev.at, ev.id
      ) >= INTERVAL '30 minutes' THEN 1
      ELSE 0
    END AS ng
  FROM ev
  LEFT JOIN users u ON u.id = ev.user_id
  WHERE ev.ch <> 'Signup'
),
grouped AS (
  SELECT
    *,
    SUM(ng) OVER (PARTITION BY k, ip, ch ORDER BY at, id) AS grp
  FROM flagged
)
SELECT
  MAX(email) AS email,
  MAX(label) AS label,
  ip,
  ch AS channel,
  MIN(at) AS first_at,
  EXTRACT(EPOCH FROM (MAX(at) - MIN(at)))::bigint AS span_s,
  COUNT(*) AS cnt
FROM grouped
GROUP BY k, ip, ch, grp
ORDER BY first_at ASC, ch ASC, k ASC, ip ASC NULLS LAST
"""
)

_METRIC_KEYS = (
    "distinct_ips_overall",
    "suspected_crawler_ips",
    "suspected_scanner_ips",
    "likely_human_web_ips",
    "signed_out_ips",
    "signup_page_ips",
    "new_web_accounts",
    "new_agent_accounts",
    "active_existing_accounts",
    "total_active_accounts",
    "web_active_accounts",
    "agent_active_accounts",
    "web_page_views",
    "agent_account_calls",
    "anonymous_agent_calls",
)


def _metric_label(key: str) -> str:
    label = key.replace("_", " ").capitalize()
    for old, new in (
        ("ips", "IPs"),
        ("web", "Web"),
        ("agent", "Agent"),
        ("Signed out", "Signed-out"),
        ("Signup page", "Signup-page"),
    ):
        label = label.replace(old, new)
    return label


def mask_email(email: str | None) -> str:
    if not email:
        return "unknown"
    local, _, dom = email.partition("@")
    return f"{local}@{dom}" if len(local) <= 6 else f"{local[:3]}***{local[-3:]}@{dom}"


def mask_ip(raw: str | None) -> str:
    try:
        addr = ipaddress.ip_address((raw or "").strip())
    except ValueError:
        return "unknown"
    if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped is not None:
        addr = addr.ipv4_mapped
    if isinstance(addr, ipaddress.IPv4Address):
        p = str(addr).split(".")
        return f"{p[0]}.{p[1]}.*.{p[3]}"
    pre = ipaddress.IPv6Network((addr, 64), strict=False).network_address.exploded.split(":")[:4]
    return ":".join(g.lstrip("0") or "0" for g in pre) + "::*"


def _rate(conv: int, elig: int) -> str:
    return "N/A" if elig <= 0 else f"{(conv / elig) * 100:.2f}".rstrip("0").rstrip(".") + "%"


def _span(secs: int) -> str:
    h, rem = divmod(max(0, int(secs)), 3600)
    m, s = divmod(rem, 60)
    return (f"{h}h {m}m" if m else f"{h}h") if h else (f"{m}m" if m else (f"{s}s" if s else "0m"))


def _fmt_et(dt: datetime) -> str:
    return dt.astimezone(ET).strftime("%Y-%m-%d %H:%M ET")


def _window(
    session: Session, start: datetime, end: datetime
) -> tuple[dict[str, int], dict[str, tuple[int, int]]]:
    params = {"start": start, "end": end}
    row = session.execute(_SUMMARY_SQL, params).mappings().one()
    counts = {k: int(row[k]) for k in _METRIC_KEYS}
    sources = {
        str(r["source"]): (int(r["eligible"]), int(r["converted"]))
        for r in session.execute(_CONV_SQL, params).mappings()
    }
    return counts, sources


def build_daily_activity_report(session: Session) -> tuple[str, str, str]:
    d = today_et()
    anchor_et = datetime(d.year, d.month, d.day, 8, 0, tzinfo=ET)
    ce = anchor_et.astimezone(UTC)
    cs, ps = ce - timedelta(hours=24), ce - timedelta(hours=48)
    prev_c, prev_s = _window(session, ps, cs)
    curr_c, curr_s = _window(session, cs, ce)
    details = session.execute(_DETAIL_SQL, {"start": cs, "end": ce}).mappings().all()

    summary = [
        f"- {_metric_label(k)}: {curr_c[k]} (prev 24h: {prev_c[k]}, delta: {curr_c[k] - prev_c[k]:+d})"
        for k in _METRIC_KEYS
    ]
    ce_t, cv_t = sum(e for e, _ in curr_s.values()), sum(v for _, v in curr_s.values())
    pe_t, pv_t = sum(e for e, _ in prev_s.values()), sum(v for _, v in prev_s.values())
    conv = [
        f"- Overall: {cv_t} / {ce_t} ({_rate(cv_t, ce_t)}) "
        f"[prev 24h: {pv_t} / {pe_t} ({_rate(pv_t, pe_t)})]"
    ]
    for src in dict.fromkeys([*curr_s, *prev_s]):
        e, v = curr_s.get(src, (0, 0))
        pe, pv = prev_s.get(src, (0, 0))
        conv.append(f"- {src}: {v} / {e} ({_rate(v, e)}) [prev 24h: {pv} / {pe} ({_rate(pv, pe)})]")
    human_detail = [
        f"- {r['label'] if r['label'] is not None else mask_email(r['email'])} | "
        f"IP {mask_ip(r['ip'])} | {r['channel']} | first {_fmt_et(r['first_at'])} | "
        f"span {_span(int(r['span_s']))} | count {int(r['cnt'])}"
        for r in details
        if r["channel"] in ("Web", "Agent")
    ] or ["- none"]
    bot_detail = [
        f"- {r['label'] if r['label'] is not None else mask_email(r['email'])} | "
        f"IP {mask_ip(r['ip'])} | {r['channel']} | first {_fmt_et(r['first_at'])} | "
        f"span {_span(int(r['span_s']))} | count {int(r['cnt'])}"
        for r in details
        if r["channel"] in ("Crawler", "Scanner")
    ] or ["- none"]

    date_iso = anchor_et.date().isoformat()
    subject = f"Portfonia daily activity — {date_iso} 08:00 ET"
    body = (
        f"Portfonia Daily Activity Report ({_fmt_et(anchor_et)})\n"
        f"Current 24h: {_fmt_et(cs)} to {_fmt_et(ce)}\n"
        f"Previous 24h: {_fmt_et(ps)} to {_fmt_et(cs)}\n\n"
        "Summary:\n"
        + "\n".join(summary)
        + "\n\nWeb Signup Conversion (visitor-linked, excluding crawlers, scanners & existing-account logins):\n"
        + "\n".join(conv)
        + "\n\nLikely Human and Agent Activity (current 24h):\n"
        + "\n".join(human_detail)
        + "\n\nCrawlers and Scanners (current 24h):\n"
        + "\n".join(bot_detail)
    )
    return date_iso, subject, body
