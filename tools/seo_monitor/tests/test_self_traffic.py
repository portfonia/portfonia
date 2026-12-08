"""The monitor's own probe requests must not count as crawler or visitor traffic,
and a failed Search Console source must not print an indexed count."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import httpx
from conftest import SITE, healthy_routes, make_client

from seo_monitor.access_log import MONITOR_MARKER, summarize
from seo_monitor.report import render_obsidian_entry, render_report
from seo_monitor.site import collect_site

Sleep = Callable[[float], None]


def test_bot_probes_carry_the_monitor_marker(no_sleep: Sleep) -> None:
    seen: list[str] = []
    routes = healthy_routes()
    pricing = routes[f"{SITE}/pricing"]

    def record(request: httpx.Request) -> httpx.Response:
        seen.append(request.headers.get("user-agent", ""))
        assert isinstance(pricing, httpx.Response)
        return pricing

    routes[f"{SITE}/pricing"] = record
    collect_site(make_client(routes), SITE, sleep=no_sleep)
    assert seen and all(MONITOR_MARKER in ua for ua in seen)


def test_summary_excludes_the_monitor_itself() -> None:
    def rec(ua: str, ref: str = "") -> dict[str, Any]:
        return {
            "ts": 1,
            "request": {"method": "GET", "uri": "/pricing"},
            "status": 200,
            "ua": ua,
            "ref": ref,
        }

    summary = summarize(
        [
            rec(f"Mozilla/5.0 (compatible; GPTBot/1.2) {MONITOR_MARKER}"),
            rec("PortfoniaSEOMonitor/1.0 (+https://portfonia.com)", ref="https://chatgpt.com/"),
            rec("Mozilla/5.0 (compatible; GPTBot/1.2)"),
        ],
        "portfonia.com",
    )
    assert summary["records"] == 1
    assert summary["crawlers"] == {"GPTBot": {"requests": 1, "status": {"200": 1}}}
    assert summary["referrals"] == {}


def _summary(gsc: dict[str, Any]) -> dict[str, Any]:
    return {
        "run_id": "r",
        "run_date_et": "2026-12-07",
        "started_at_et": "x",
        "status": "PARTIAL",
        "baseline": False,
        "findings": {"new": [], "persisting": [], "resolved": [], "unverified": []},
        "sources": {
            "site": {"status": "ok", "data": {"sitemap_url_count": 56, "fetched_ok": 56}},
            "robots": {"status": "ok", "data": {}},
            "gsc": gsc,
            "bing": {"status": "not_configured", "data": {}},
            "access_log": {"status": "not_configured", "data": {}},
        },
    }


def test_failed_gsc_prints_no_indexed_count() -> None:
    failed_gsc = {"status": "failed", "error": "HTTP 403", "data": {"inspected": 0}}
    entry = render_obsidian_entry(_summary(failed_gsc), "/runs/x", "")
    report = render_report(_summary(failed_gsc))
    assert "indexed" not in entry.lower()
    assert "verdict of PASS" not in report
    assert "Not available (failed)" in report


def test_ok_gsc_still_prints_indexed_count() -> None:
    ok_gsc = {"status": "ok", "data": {"inspected": 56, "indexed": 40, "performance": {}}}
    assert "Google indexed (PASS): 40 / 56" in render_obsidian_entry(_summary(ok_gsc), "/r", "")
