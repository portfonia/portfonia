"""Markdown report and the short Obsidian entry."""

from __future__ import annotations

from typing import Any

MAX_LISTED = 30


def _pct(value: float) -> str:
    return f"{value * 100:.1f}%"


def _delta(cur: float, prev: float) -> str:
    if prev == 0:
        return "n/a" if cur == 0 else "new"
    return f"{(cur - prev) / prev * 100:+.0f}%"


def _findings_block(title: str, items: list[dict[str, Any]]) -> list[str]:
    lines = [f"### {title} ({len(items)})", ""]
    if not items:
        return [*lines, "None.", ""]
    for item in items[:MAX_LISTED]:
        lines.append(f"- `{item['rule_id']}` {item['scope']} (first seen {item['first_seen']})")
    if len(items) > MAX_LISTED:
        lines.append(f"- ... {len(items) - MAX_LISTED} more in findings.json")
    return [*lines, ""]


def _perf_lines(perf: dict[str, Any]) -> list[str]:
    if not perf.get("latest_date"):
        return ["No Search Analytics rows returned yet.", ""]
    lines = [
        f"Data through {perf['latest_date']} (final data only).",
        "",
        "| Window | Clicks | Impressions | CTR | Avg position | Impressions vs previous |",
        "|---|---|---|---|---|---|",
    ]
    for label, cur_key, prev_key in (
        ("Last 7 days", "last_7", "prev_7"),
        ("Last 28 days", "last_28", "prev_28"),
    ):
        cur, prev = perf[cur_key], perf[prev_key]
        lines.append(
            f"| {label} | {cur['clicks']:.0f} | {cur['impressions']:.0f} | {_pct(cur['ctr'])} | "
            f"{cur['position']:.1f} | {_delta(cur['impressions'], prev['impressions'])} |"
        )
    return [*lines, ""]


def _cell(value: object, limit: int = 120) -> str:
    """One Markdown table cell: no pipes or newlines, bounded length."""
    text = " ".join(str(value).split()).replace("|", "/")
    return text if len(text) <= limit else text[: limit - 3] + "..."


def _top_table(rows: list[dict[str, Any]], label: str, position_key: str) -> list[str]:
    if not rows:
        return [f"No {label.lower()} rows.", ""]
    lines = [f"| {label} | Clicks | Impressions | Position |", "|---|---|---|---|"]
    for r in rows:
        lines.append(
            f"| {_cell(r['key'])} | {r.get('clicks')} | {r.get('impressions')} | "
            f"{float(r.get(position_key) or 0):.1f} |"
        )
    return [*lines, ""]


def render_report(summary: dict[str, Any]) -> str:
    sources = summary["sources"]
    lines = [
        f"# Portfonia SEO weekly - {summary['run_date_et']}",
        "",
        f"Run `{summary['run_id']}`, status **{summary['status']}**, "
        f"started {summary['started_at_et']} ET.",
        "",
        "## Sources",
        "",
        "| Source | Status | Error |",
        "|---|---|---|",
    ]
    for name, src in sources.items():
        lines.append(f"| {name} | {src['status']} | {src.get('error') or ''} |")
    site = sources["site"].get("data", {})
    lines += [
        "",
        f"Sitemap URLs: {site.get('sitemap_url_count', 'n/a')}; fetched with HTTP 200: "
        f"{site.get('fetched_ok', 'n/a')}.",
    ]
    gsc = sources["gsc"].get("data", {}) if sources["gsc"]["status"] == "ok" else {}
    if gsc:
        lines.append(
            f"Search Console: {gsc.get('indexed')} of {gsc.get('inspected')} sitemap URLs "
            "have an indexing verdict of PASS (denominator: sitemap URLs inspected, not the "
            "whole property)."
        )
    lines.append("")

    f = summary["findings"]
    lines += ["## Findings", ""]
    if summary.get("baseline"):
        lines += ["First run: every finding is reported as new (baseline).", ""]
    for title, key in (
        ("New", "new"),
        ("Persisting", "persisting"),
        ("Resolved", "resolved"),
        ("Unverified (not re-checked)", "unverified"),
    ):
        lines += _findings_block(title, f[key])

    lines += ["## Google Search Console", ""]
    if gsc:
        lines += _perf_lines(gsc.get("performance", {}))
        lines += ["Brand queries (last 28 days):", ""]
        lines += _top_table(gsc.get("brand_queries", []), "Query", "position")
        lines += ["Top queries (last 28 days):", ""]
        lines += _top_table(gsc.get("top_queries", []), "Query", "position")
        lines += ["Top pages (last 28 days):", ""]
        lines += _top_table(gsc.get("top_pages", []), "Page", "position")
        for sm in gsc.get("sitemaps", []):
            lines.append(
                f"- Sitemap {sm.get('path')}: last downloaded {sm.get('lastDownloaded')}, "
                f"errors {sm.get('errors')}, warnings {sm.get('warnings')}"
            )
        lines.append("")
    else:
        lines += [f"Not available ({sources['gsc']['status']}).", ""]

    lines += ["## Bing Webmaster", ""]
    bing = sources["bing"].get("data", {})
    if bing:
        lines += [f"Query stats for the week of {bing.get('query_stats_date')}:", ""]
        lines += _top_table(bing.get("top_queries", []), "Query", "avg_position")
        lines += [f"Page stats for the week of {bing.get('page_stats_date')}:", ""]
        lines += _top_table(bing.get("top_pages", []), "Page", "avg_position")
        crawl = bing.get("crawl_latest", {})
        lines += [
            "Latest crawl stats: " + ", ".join(f"{k} {v}" for k, v in crawl.items()),
            "",
        ]
    else:
        lines += [f"Not available ({sources['bing']['status']}).", ""]

    lines += ["## Crawler and AI-referrer traffic (last 7 days)", ""]
    access = sources["access_log"].get("data", {})
    if access:
        lines.append(
            f"{access.get('records')} logged requests; {access.get('human_page_views')} "
            "non-crawler page views."
        )
        lines += ["", "| Crawler | Requests | Status mix |", "|---|---|---|"]
        for name, item in access.get("crawlers", {}).items():
            mix = ", ".join(f"{k}: {v}" for k, v in sorted(item["status"].items()))
            lines.append(f"| {name} | {item['requests']} | {mix} |")
        lines += [
            "",
            "Referrals by source (page views): "
            + (", ".join(f"{k} {v}" for k, v in access.get("referrals", {}).items()) or "none"),
            "",
        ]
        for name, paths in access.get("ai_crawler_top_paths", {}).items():
            lines.append(f"- {name}: " + ", ".join(f"{p} ({n})" for p, n in paths))
        lines.append("")
    else:
        lines += [f"Not available ({sources['access_log']['status']}).", ""]
    return "\n".join(lines).rstrip() + "\n"


def render_obsidian_entry(summary: dict[str, Any], run_dir: str, report_md: str) -> str:
    """Short summary plus the full report in a collapsed callout, so the note is
    readable on any device; the host path stays for agents on the agent host."""
    f = summary["findings"]
    sources = summary["sources"]
    site = sources["site"].get("data", {})
    gsc = sources["gsc"].get("data", {}) if sources["gsc"]["status"] == "ok" else {}
    access = sources["access_log"].get("data", {})
    perf = gsc.get("performance", {}) if gsc else {}
    lines = [
        f"## {summary['run_date_et']} - {summary['status']}",
        "",
        f"- Findings: {len(f['new'])} new, {len(f['persisting'])} persisting, "
        f"{len(f['resolved'])} resolved, {len(f['unverified'])} unverified",
        "- Sources: " + ", ".join(f"{k} {v['status']}" for k, v in sources.items()),
        f"- Sitemap URLs {site.get('sitemap_url_count', 'n/a')}, HTTP 200 "
        f"{site.get('fetched_ok', 'n/a')}",
    ]
    if gsc:
        lines.append(f"- Google indexed (PASS): {gsc.get('indexed')} / {gsc.get('inspected')}")
        if perf.get("latest_date"):
            last7 = perf["last_7"]
            lines.append(
                f"- Google last 7 days to {perf['latest_date']}: {last7['clicks']:.0f} clicks, "
                f"{last7['impressions']:.0f} impressions"
            )
    if access:
        ai = sum(
            v["requests"]
            for k, v in access.get("crawlers", {}).items()
            if k not in {"Googlebot", "bingbot"}
        )
        lines.append(
            f"- Access log 7 days: {ai} AI-crawler requests; referrals "
            + (", ".join(f"{k} {v}" for k, v in access.get("referrals", {}).items()) or "none")
        )
    for item in f["new"][:10]:
        lines.append(f"- New: `{item['rule_id']}` {item['scope']}")
    lines += [f"- Run files on the agent host: `{run_dir}/report.md`", ""]
    report_lines = report_md.splitlines()
    if report_lines and report_lines[0].startswith("# "):
        report_lines = report_lines[1:]  # the entry heading already names the run
    while report_lines and not report_lines[0].strip():
        report_lines = report_lines[1:]
    lines.append("> [!note]- Full report")
    lines += [f"> {line}" if line.strip() else ">" for line in report_lines]
    lines.append("")
    return "\n".join(lines) + "\n"
