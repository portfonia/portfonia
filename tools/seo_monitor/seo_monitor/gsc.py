"""Google Search Console (read-only): URL Inspection, Search Analytics, Sitemaps."""

from __future__ import annotations

import time
from collections.abc import Callable
from datetime import date, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import quote

import httpx

from seo_monitor.model import SourceResult, failed
from seo_monitor.net import Sleep, request_with_retry

SCOPE = "https://www.googleapis.com/auth/webmasters.readonly"
INSPECT_URL = "https://searchconsole.googleapis.com/v1/urlInspection/index:inspect"
WEBMASTERS = "https://www.googleapis.com/webmasters/v3/sites/"
TOP_N = 20
LOOKBACK_DAYS = 70  # covers 28 + 28 days plus processing delay


class GscApiError(RuntimeError):
    pass


def service_account_token(credentials_file: Path) -> str:
    from google.auth.transport.requests import Request
    from google.oauth2 import service_account

    creds = service_account.Credentials.from_service_account_file(  # type: ignore[no-untyped-call]
        str(credentials_file), scopes=[SCOPE]
    )
    creds.refresh(Request())
    token = creds.token
    if not isinstance(token, str):
        raise GscApiError("service account returned no access token")
    return token


def _call(
    client: httpx.Client, method: str, url: str, token: str, sleep: Sleep, **kwargs: Any
) -> dict[str, Any]:
    response = request_with_retry(
        client, method, url, headers={"authorization": f"Bearer {token}"}, sleep=sleep, **kwargs
    )
    if response.status_code != 200:
        # Google error bodies carry no secrets; keep the status and message only.
        try:
            message = response.json().get("error", {}).get("message", "")
        except ValueError:
            message = ""
        raise GscApiError(f"HTTP {response.status_code} {message}"[:300])
    body = response.json()
    if not isinstance(body, dict):
        raise GscApiError("unexpected response shape")
    return body


def _window(daily: dict[str, dict[str, float]], end: date, days: int) -> dict[str, float]:
    clicks = impressions = weighted_pos = 0.0
    for offset in range(days):
        row = daily.get((end - timedelta(days=offset)).isoformat())
        if row:
            clicks += row["clicks"]
            impressions += row["impressions"]
            weighted_pos += row["position"] * row["impressions"]
    return {
        "clicks": clicks,
        "impressions": impressions,
        "ctr": clicks / impressions if impressions else 0.0,
        "position": weighted_pos / impressions if impressions else 0.0,
    }


def summarize_daily(rows: list[dict[str, Any]]) -> dict[str, Any]:
    daily = {
        r["keys"][0]: {
            "clicks": float(r.get("clicks", 0)),
            "impressions": float(r.get("impressions", 0)),
            "position": float(r.get("position", 0)),
        }
        for r in rows
    }
    if not daily:
        return {"latest_date": None}
    latest = max(date.fromisoformat(d) for d in daily)
    return {
        "latest_date": latest.isoformat(),
        "last_7": _window(daily, latest, 7),
        "prev_7": _window(daily, latest - timedelta(days=7), 7),
        "last_28": _window(daily, latest, 28),
        "prev_28": _window(daily, latest - timedelta(days=28), 28),
    }


def _rows(body: dict[str, Any]) -> list[dict[str, Any]]:
    rows = body.get("rows", [])
    return rows if isinstance(rows, list) else []


def _top(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    ordered = sorted(rows, key=lambda r: (-r.get("impressions", 0), -r.get("clicks", 0)))
    return [
        {
            "key": r["keys"][0],
            "clicks": r.get("clicks", 0),
            "impressions": r.get("impressions", 0),
            "ctr": r.get("ctr", 0),
            "position": r.get("position", 0),
        }
        for r in ordered[:TOP_N]
    ]


def collect_gsc(
    client: httpx.Client,
    prop: str,
    urls: list[str],
    brand_terms: tuple[str, ...],
    *,
    token_provider: Callable[[], str],
    today: date,
    sleep: Sleep = time.sleep,
) -> SourceResult:
    result = SourceResult(name="gsc", status="ok")
    try:
        token = token_provider()
    except Exception as exc:  # auth library raises several unrelated types
        return failed("gsc", exc)
    site_path = WEBMASTERS + quote(prop, safe="")
    inspections: dict[str, Any] = {}
    try:
        for url in urls:
            body = _call(
                client,
                "POST",
                INSPECT_URL,
                token,
                sleep,
                json={"inspectionUrl": url, "siteUrl": prop, "languageCode": "en-US"},
            )
            inspections[url] = body
            status = body.get("inspectionResult", {}).get("indexStatusResult", {})
            verdict = status.get("verdict")
            result.check(
                "gsc-not-indexed",
                url,
                verdict != "PASS",
                verdict=verdict,
                coverage_state=status.get("coverageState"),
                last_crawl_time=status.get("lastCrawlTime"),
            )
            google_c, user_c = status.get("googleCanonical"), status.get("userCanonical")
            if google_c and user_c:
                result.check(
                    "gsc-canonical-mismatch",
                    url,
                    google_c != user_c,
                    google_canonical=google_c,
                    user_canonical=user_c,
                )

        start = (today - timedelta(days=LOOKBACK_DAYS)).isoformat()
        end = today.isoformat()

        def query(dimensions: list[str], start_date: str) -> list[dict[str, Any]]:
            body = _call(
                client,
                "POST",
                site_path + "/searchAnalytics/query",
                token,
                sleep,
                json={
                    "startDate": start_date,
                    "endDate": end,
                    "dimensions": dimensions,
                    "rowLimit": 25000,
                    "dataState": "final",
                },
            )
            return _rows(body)

        daily = summarize_daily(query(["date"], start))
        latest = daily.get("latest_date")
        top_queries: list[dict[str, Any]] = []
        top_pages: list[dict[str, Any]] = []
        brand: list[dict[str, Any]] = []
        if latest:
            start_28 = (date.fromisoformat(latest) - timedelta(days=27)).isoformat()
            query_rows = query(["query"], start_28)
            top_queries = _top(query_rows)
            top_pages = _top(query(["page"], start_28))
            brand = _top(
                [r for r in query_rows if any(t in r["keys"][0].lower() for t in brand_terms)]
            )
        sitemaps = _call(client, "GET", site_path + "/sitemaps", token, sleep).get("sitemap", [])
    except (httpx.HTTPError, GscApiError, ValueError, KeyError) as exc:
        out = failed("gsc", exc)
        out.evaluated = result.evaluated
        out.findings = result.findings
        # Keep the raw responses already collected (Contract: raw JSON is stored).
        out.data = {"inspected": len(inspections), "raw_inspections": inspections}
        return out
    result.data = {
        "inspected": len(inspections),
        "indexed": sum(
            1
            for b in inspections.values()
            if b.get("inspectionResult", {}).get("indexStatusResult", {}).get("verdict") == "PASS"
        ),
        "performance": daily,
        "top_queries": top_queries,
        "top_pages": top_pages,
        "brand_queries": brand,
        "sitemaps": [
            {
                k: s.get(k)
                for k in (
                    "path",
                    "lastSubmitted",
                    "lastDownloaded",
                    "isPending",
                    "errors",
                    "warnings",
                )
            }
            for s in sitemaps
        ],
        "raw_inspections": inspections,
    }
    return result
