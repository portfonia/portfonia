"""Bing Webmaster API (read methods only)."""

from __future__ import annotations

import re
import time
from datetime import UTC, datetime
from typing import Any

import httpx

from seo_monitor.model import SourceResult, failed
from seo_monitor.net import Sleep, request_with_retry

API = "https://ssl.bing.com/webmaster/api.svc/json/"
METHODS = ("GetQueryStats", "GetPageStats", "GetCrawlStats")
TOP_N = 20
_DATE = re.compile(r"/Date\((-?\d+)")


class BingApiError(RuntimeError):
    pass


def bing_date(value: Any) -> str | None:
    """Convert Bing's ``/Date(1700000000000-0800)/`` into an ISO date."""
    match = _DATE.search(str(value)) if value is not None else None
    if not match:
        return None
    return datetime.fromtimestamp(int(match.group(1)) / 1000, tz=UTC).date().isoformat()


def _get(client: httpx.Client, method: str, site: str, key: str, sleep: Sleep) -> list[Any]:
    response = request_with_retry(
        client, "GET", API + method, params={"siteUrl": site, "apikey": key}, sleep=sleep
    )
    if response.status_code != 200:
        # Never include the request URL: it carries the API key.
        raise BingApiError(f"{method} HTTP {response.status_code}")
    body = response.json()
    rows = body.get("d") if isinstance(body, dict) else None
    if not isinstance(rows, list):
        raise BingApiError(f"{method} unexpected response shape")
    return rows


def _latest_bucket(rows: list[dict[str, Any]]) -> tuple[str | None, list[dict[str, Any]]]:
    dated = [(bing_date(r.get("Date")), r) for r in rows]
    dates = [d for d, _ in dated if d]
    if not dates:
        return None, []
    latest = max(dates)
    bucket = [r for d, r in dated if d == latest]
    bucket.sort(key=lambda r: -float(r.get("Impressions", 0) or 0))
    return latest, [
        {
            "key": r.get("Query"),
            "clicks": r.get("Clicks"),
            "impressions": r.get("Impressions"),
            "avg_position": r.get("AvgImpressionPosition"),
        }
        for r in bucket[:TOP_N]
    ]


def collect_bing(
    client: httpx.Client, site_url: str, api_key: str, *, sleep: Sleep = time.sleep
) -> SourceResult:
    try:
        queries = _get(client, "GetQueryStats", site_url, api_key, sleep)
        pages = _get(client, "GetPageStats", site_url, api_key, sleep)
        crawl = _get(client, "GetCrawlStats", site_url, api_key, sleep)
    except (httpx.HTTPError, BingApiError, ValueError) as exc:
        return failed("bing", exc)
    q_date, top_queries = _latest_bucket(queries)
    p_date, top_pages = _latest_bucket(pages)
    crawl_sorted = sorted(crawl, key=lambda r: bing_date(r.get("Date")) or "")
    last = crawl_sorted[-1] if crawl_sorted else {}
    return SourceResult(
        name="bing",
        status="ok",
        data={
            "query_stats_date": q_date,
            "top_queries": top_queries,
            "page_stats_date": p_date,
            "top_pages": top_pages,  # PageStats rows carry the page URL in "Query"
            "crawl_latest": {
                "date": bing_date(last.get("Date")),
                **{
                    k: last.get(k)
                    for k in (
                        "CrawledPages",
                        "InIndex",
                        "CrawlErrors",
                        "InLinks",
                        "BlockedByRobotsTxt",
                    )
                },
            },
        },
    )
