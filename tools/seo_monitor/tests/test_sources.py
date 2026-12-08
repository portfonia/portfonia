from __future__ import annotations

import json
from collections.abc import Callable
from datetime import date, timedelta
from pathlib import Path

import httpx
from conftest import make_client

from seo_monitor.access_log import (
    collect_access_log,
    crawler_family,
    referrer_group,
    summarize,
)
from seo_monitor.bing import bing_date, collect_bing
from seo_monitor.config import AccessLogConfig
from seo_monitor.gsc import INSPECT_URL, WEBMASTERS, collect_gsc, summarize_daily

Sleep = Callable[[float], None]
PROP = "sc-domain:example.test"
SITE_PATH = WEBMASTERS + "sc-domain%3Aexample.test"


def inspection(verdict: str, coverage: str, google: str, user: str) -> dict[str, object]:
    return {
        "inspectionResult": {
            "indexStatusResult": {
                "verdict": verdict,
                "coverageState": coverage,
                "googleCanonical": google,
                "userCanonical": user,
                "lastCrawlTime": "2026-12-01T00:00:00Z",
            }
        }
    }


def gsc_routes(today: date) -> dict[str, Callable[[httpx.Request], httpx.Response]]:
    def inspect(request: httpx.Request) -> httpx.Response:
        url = json.loads(request.content)["inspectionUrl"]
        if url.endswith("/a"):
            return httpx.Response(200, json=inspection("PASS", "Submitted and indexed", url, url))
        return httpx.Response(
            200,
            json=inspection("NEUTRAL", "Crawled - currently not indexed", "https://x.test/a", url),
        )

    def analytics(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        dims = body["dimensions"]
        assert body["dataState"] == "final"
        if dims == ["date"]:
            latest = today - timedelta(days=3)
            rows = [
                {
                    "keys": [(latest - timedelta(days=i)).isoformat()],
                    "clicks": 1,
                    "impressions": 10,
                    "position": 5.0,
                }
                for i in range(56)
            ]
            return httpx.Response(200, json={"rows": rows})
        if dims == ["query"]:
            return httpx.Response(
                200,
                json={
                    "rows": [
                        {
                            "keys": ["portfonia"],
                            "clicks": 3,
                            "impressions": 9,
                            "ctr": 0.33,
                            "position": 1.2,
                        },
                        {
                            "keys": ["portfolio news tool"],
                            "clicks": 0,
                            "impressions": 40,
                            "ctr": 0,
                            "position": 30.0,
                        },
                    ]
                },
            )
        return httpx.Response(
            200,
            json={
                "rows": [
                    {
                        "keys": ["https://x.test/a"],
                        "clicks": 3,
                        "impressions": 49,
                        "ctr": 0.06,
                        "position": 9.0,
                    },
                ]
            },
        )

    return {
        INSPECT_URL: inspect,
        SITE_PATH + "/searchAnalytics/query": analytics,
        SITE_PATH + "/sitemaps": lambda _r: httpx.Response(
            200,
            json={
                "sitemap": [
                    {
                        "path": "https://x.test/sitemap.xml",
                        "lastDownloaded": "2026-12-05",
                        "errors": "0",
                        "warnings": "0",
                    }
                ]
            },
        ),
    }


def test_gsc_collects_findings_and_metrics(no_sleep: Sleep) -> None:
    today = date(2026, 12, 7)
    result = collect_gsc(
        make_client(gsc_routes(today)),
        PROP,
        ["https://x.test/a", "https://x.test/b"],
        ("portfonia",),
        token_provider=lambda: "tok",
        today=today,
        sleep=no_sleep,
    )
    assert result.status == "ok"
    keys = {f.key for f in result.findings}
    assert keys == {
        ("gsc-not-indexed", "https://x.test/b"),
        ("gsc-canonical-mismatch", "https://x.test/b"),
    }
    not_indexed = next(f for f in result.findings if f.rule_id == "gsc-not-indexed")
    assert not_indexed.detail["coverage_state"] == "Crawled - currently not indexed"
    assert result.data["inspected"] == 2 and result.data["indexed"] == 1
    perf = result.data["performance"]
    assert perf["latest_date"] == "2026-12-04"
    assert perf["last_7"]["clicks"] == 7 and perf["prev_28"]["impressions"] == 280
    assert [q["key"] for q in result.data["brand_queries"]] == ["portfonia"]
    assert result.data["top_queries"][0]["key"] == "portfolio news tool"
    assert result.data["raw_inspections"]["https://x.test/a"]["inspectionResult"]


def test_gsc_auth_error_fails_source_only(no_sleep: Sleep) -> None:
    routes = {
        INSPECT_URL: lambda _r: httpx.Response(
            403, json={"error": {"message": "User does not have sufficient permission"}}
        )
    }
    result = collect_gsc(
        make_client(routes),
        PROP,
        ["https://x.test/a"],
        ("portfonia",),
        token_provider=lambda: "tok",
        today=date(2026, 12, 7),
        sleep=no_sleep,
    )
    assert result.status == "failed"
    assert "403" in (result.error or "") and "sufficient permission" in (result.error or "")


def test_gsc_token_failure(no_sleep: Sleep) -> None:
    def broken() -> str:
        raise ValueError("bad key file")

    result = collect_gsc(
        make_client({}),
        PROP,
        ["https://x.test/a"],
        (),
        token_provider=broken,
        today=date(2026, 12, 7),
        sleep=no_sleep,
    )
    assert result.status == "failed" and result.findings == []


def test_gsc_rate_limit_is_retried(no_sleep: Sleep) -> None:
    calls = {"n": 0}
    today = date(2026, 12, 7)
    routes = gsc_routes(today)
    inspect = routes[INSPECT_URL]

    def limited(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        if calls["n"] == 1:
            return httpx.Response(429, headers={"retry-after": "1"})
        return inspect(request)

    routes[INSPECT_URL] = limited
    result = collect_gsc(
        make_client(routes),
        PROP,
        ["https://x.test/a"],
        (),
        token_provider=lambda: "t",
        today=today,
        sleep=no_sleep,
    )
    assert result.status == "ok" and calls["n"] == 2


def test_summarize_daily_empty() -> None:
    assert summarize_daily([]) == {"latest_date": None}


def test_bing_collects_and_never_leaks_key(no_sleep: Sleep) -> None:
    def ok(method: str) -> Callable[[httpx.Request], httpx.Response]:
        def handler(request: httpx.Request) -> httpx.Response:
            assert request.url.params["apikey"] == "SENTINEL-KEY"
            if method == "GetCrawlStats":
                return httpx.Response(
                    200,
                    json={
                        "d": [
                            {
                                "Date": "/Date(1764460800000-0800)/",
                                "CrawledPages": 5,
                                "InIndex": 40,
                            },
                            {
                                "Date": "/Date(1765065600000-0800)/",
                                "CrawledPages": 7,
                                "InIndex": 42,
                            },
                        ]
                    },
                )
            return httpx.Response(
                200,
                json={
                    "d": [
                        {
                            "Date": "/Date(1765065600000-0800)/",
                            "Query": "portfonia",
                            "Clicks": 2,
                            "Impressions": 5,
                            "AvgImpressionPosition": 1.4,
                        },
                        {
                            "Date": "/Date(1764460800000-0800)/",
                            "Query": "old",
                            "Clicks": 9,
                            "Impressions": 99,
                            "AvgImpressionPosition": 3,
                        },
                    ]
                },
            )

        return handler

    def router(request: httpx.Request) -> httpx.Response:
        method = request.url.path.rsplit("/", 1)[-1]
        return ok(method)(request)

    client = httpx.Client(transport=httpx.MockTransport(router))
    result = collect_bing(client, "https://x.test/", "SENTINEL-KEY", sleep=no_sleep)
    assert result.status == "ok"
    assert [q["key"] for q in result.data["top_queries"]] == ["portfonia"]
    assert result.data["crawl_latest"]["CrawledPages"] == 7
    assert "SENTINEL-KEY" not in json.dumps(result.data)


def test_bing_error_does_not_include_key(no_sleep: Sleep) -> None:
    client = httpx.Client(transport=httpx.MockTransport(lambda _r: httpx.Response(401)))
    result = collect_bing(client, "https://x.test/", "SENTINEL-KEY", sleep=no_sleep)
    assert result.status == "failed" and "SENTINEL-KEY" not in (result.error or "")


def test_bing_date() -> None:
    assert bing_date("/Date(1765065600000-0800)/") == "2025-12-07"
    assert bing_date(None) is None


def test_crawler_family_and_referrer_group() -> None:
    assert crawler_family("Mozilla/5.0 (compatible; OAI-SearchBot/1.0)") == "OAI-SearchBot"
    assert crawler_family("Mozilla/5.0 (compatible; GPTBot/1.2)") == "GPTBot"
    assert crawler_family("Mozilla/5.0 Chrome/131") is None
    assert referrer_group("https://chatgpt.com/", "portfonia.com") == "ChatGPT"
    assert referrer_group("https://www.google.co.uk/", "portfonia.com") == "Google"
    assert referrer_group("https://gemini.google.com/app", "portfonia.com") == "Gemini"
    assert referrer_group("https://portfonia.com/pricing", "portfonia.com") is None
    assert referrer_group("", "portfonia.com") is None
    assert referrer_group("https://news.example/", "portfonia.com") == "Other"


def _rec(
    uri: str,
    ua: str = "Mozilla/5.0 Chrome",
    ref: str = "",
    status: int = 200,
    ts: float = 2_000_000_000,
) -> dict[str, object]:
    return {
        "ts": ts,
        "request": {"method": "GET", "host": "portfonia.com", "uri": uri},
        "status": status,
        "ua": ua,
        "ref": ref,
    }


def test_access_summary_excludes_assets_and_counts_crawlers() -> None:
    summary = summarize(
        [
            _rec("/", ref="https://chatgpt.com/"),
            _rec("/pricing", ref="https://www.perplexity.ai/search"),
            _rec("/_next/static/chunk.js", ref="https://chatgpt.com/"),
            _rec("/og/en.png", ref="https://chatgpt.com/"),
            _rec("/guides", ua="Mozilla/5.0 (compatible; GPTBot/1.2)"),
            _rec("/missing", ua="Mozilla/5.0 (compatible; ClaudeBot/1.0)", status=404),
            _rec("/about", ref="https://portfonia.com/"),
        ],
        "portfonia.com",
    )
    assert summary["human_page_views"] == 3
    assert summary["referrals"] == {"ChatGPT": 1, "Perplexity": 1}
    assert summary["crawlers"]["GPTBot"] == {"requests": 1, "status": {"200": 1}}
    assert summary["crawlers"]["ClaudeBot"]["status"] == {"404": 1}
    assert summary["ai_crawler_top_paths"]["GPTBot"] == [("/guides", 1)]


def test_collect_access_log_window_and_failure(tmp_path: Path) -> None:
    cfg = AccessLogConfig("gate@host", tmp_path / "key")
    now = 2_000_000_000.0
    lines = "\n".join(
        json.dumps(r)
        for r in (
            _rec("/", ts=now - 100),
            _rec("/old", ts=now - 8 * 86400),
        )
    )
    seen: list[list[str]] = []

    def runner(args: list[str]) -> str:
        seen.append(args)
        return lines

    result = collect_access_log(cfg, "portfonia.com", now, runner=runner)
    assert result.status == "ok" and result.data["records"] == 1
    assert seen[0][-1] == f"seo-access-log {int(now - 7 * 86400)}"

    def broken(_args: list[str]) -> str:
        raise RuntimeError("ssh gate exited 255")

    assert collect_access_log(cfg, "portfonia.com", now, runner=broken).status == "failed"
