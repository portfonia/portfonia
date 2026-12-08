"""Crawler and AI-referrer traffic from the filtered public-site access log.

Records arrive as JSON lines from a read-only SSH forced-command gate verb
(``seo-access-log <since_epoch>``). Each record holds only the fields the
Caddy filter keeps: ts, request.method/host/uri (no query), status, size,
duration, ua and ref (no query).
"""

from __future__ import annotations

import json
import subprocess
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable
from typing import Any
from urllib.parse import urlsplit

from seo_monitor.config import AccessLogConfig
from seo_monitor.model import SourceResult, failed

WINDOW_SECONDS = 7 * 86400
# Every request the monitor itself sends carries this token (its default user
# agent and its crawler-UA probes); such records are not counted as traffic.
MONITOR_MARKER = "PortfoniaSEOMonitor"
TOP_PATHS = 10
# Order matters: the first matching token names the family.
CRAWLERS = (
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
AI_CRAWLERS = {
    "OAI-SearchBot",
    "ChatGPT-User",
    "GPTBot",
    "Claude-SearchBot",
    "Claude-User",
    "ClaudeBot",
    "Perplexity-User",
    "PerplexityBot",
    "CCBot",
    "Bytespider",
    "meta-externalagent",
    "Amazonbot",
    "Applebot",
}
REFERRERS = (
    ("chatgpt.com", "ChatGPT"),
    ("chat.openai.com", "ChatGPT"),
    ("perplexity.ai", "Perplexity"),
    ("claude.ai", "Claude"),
    ("gemini.google.com", "Gemini"),
    ("copilot.microsoft.com", "Copilot"),
    ("bing.com", "Bing"),
    ("duckduckgo.com", "DuckDuckGo"),
    ("github.com", "GitHub"),
)
STATIC_SUFFIXES = (
    ".js",
    ".css",
    ".png",
    ".jpg",
    ".jpeg",
    ".gif",
    ".svg",
    ".ico",
    ".webp",
    ".woff",
    ".woff2",
    ".map",
    ".json",
    ".xml",
)

Runner = Callable[[list[str]], str]


def crawler_family(ua: str) -> str | None:
    lowered = ua.lower()
    for token in CRAWLERS:
        if token.lower() in lowered:
            return token
    return None


def referrer_group(ref: str, own_host: str) -> str | None:
    host = (urlsplit(ref).hostname or "").lower() if ref else ""
    if not host or host == own_host or host.endswith("." + own_host):
        return None
    for suffix, name in REFERRERS:
        if host == suffix or host.endswith("." + suffix):
            return name
    labels = host.split(".")
    if "google" in labels:
        return "Google"
    return "Other"


def is_page_view(record: dict[str, Any]) -> bool:
    request = record.get("request", {})
    path = str(request.get("uri", ""))
    return (
        request.get("method") == "GET"
        and record.get("status") == 200
        and not path.startswith(("/_next/", "/api/"))
        and not path.lower().endswith(STATIC_SUFFIXES)
    )


def summarize(records: Iterable[dict[str, Any]], own_host: str) -> dict[str, Any]:
    crawler_counts: Counter[str] = Counter()
    crawler_status: dict[str, Counter[str]] = defaultdict(Counter)
    ai_paths: dict[str, Counter[str]] = defaultdict(Counter)
    referrals: Counter[str] = Counter()
    page_views = total = 0
    for record in records:
        ua = str(record.get("ua", ""))
        if MONITOR_MARKER in ua:
            continue
        total += 1
        family = crawler_family(ua)
        path = str(record.get("request", {}).get("uri", ""))
        if family:
            crawler_counts[family] += 1
            crawler_status[family][str(record.get("status"))] += 1
            if family in AI_CRAWLERS:
                ai_paths[family][path] += 1
            continue
        if is_page_view(record):
            page_views += 1
            group = referrer_group(str(record.get("ref", "")), own_host)
            if group:
                referrals[group] += 1
    return {
        "records": total,
        "human_page_views": page_views,
        "crawlers": {
            name: {"requests": count, "status": dict(crawler_status[name])}
            for name, count in crawler_counts.most_common()
        },
        "ai_crawler_top_paths": {
            name: paths.most_common(TOP_PATHS) for name, paths in sorted(ai_paths.items())
        },
        "referrals": dict(referrals.most_common()),
    }


def parse_lines(text: str) -> list[dict[str, Any]]:
    records = []
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        record = json.loads(line)
        if isinstance(record, dict):
            records.append(record)
    return records


def default_runner(args: list[str]) -> str:
    completed = subprocess.run(args, capture_output=True, text=True, timeout=120, check=False)
    if completed.returncode != 0:
        raise RuntimeError(
            f"ssh gate exited {completed.returncode}: {completed.stderr.strip()[:200]}"
        )
    return completed.stdout


def collect_access_log(
    cfg: AccessLogConfig, own_host: str, now_epoch: float, *, runner: Runner = default_runner
) -> SourceResult:
    since = int(now_epoch - WINDOW_SECONDS)
    args = [
        "ssh",
        "-i",
        str(cfg.ssh_key),
        "-o",
        "BatchMode=yes",
        "-o",
        "ConnectTimeout=15",
        *cfg.ssh_options,
        cfg.ssh_target,
        f"seo-access-log {since}",
    ]
    try:
        records = parse_lines(runner(args))
    except (RuntimeError, OSError, subprocess.TimeoutExpired, ValueError) as exc:
        return failed("access_log", exc)
    in_window = [r for r in records if float(r.get("ts", 0)) >= since]
    return SourceResult(
        name="access_log",
        status="ok",
        data={"since_epoch": since, **summarize(in_window, own_host)},
    )
