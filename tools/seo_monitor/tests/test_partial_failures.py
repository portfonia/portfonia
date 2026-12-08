"""Partial failures must keep the evidence already collected."""

from __future__ import annotations

import os
import time
from collections.abc import Callable
from datetime import date
from pathlib import Path

import httpx
import pytest
from conftest import make_client
from test_runs import FakeGit
from test_sources import PROP, SITE_PATH, gsc_routes

from seo_monitor.config import ObsidianConfig
from seo_monitor.gsc import collect_gsc
from seo_monitor.model import SourceResult, failed
from seo_monitor.publish import append_obsidian
from seo_monitor.report import render_report
from seo_monitor.runner import run_status

Sleep = Callable[[float], None]


def test_gsc_keeps_raw_inspections_when_a_later_call_fails(no_sleep: Sleep) -> None:
    today = date(2026, 12, 7)
    routes = gsc_routes(today)
    routes[SITE_PATH + "/sitemaps"] = lambda _r: httpx.Response(
        403, json={"error": {"message": "denied"}}
    )
    result = collect_gsc(
        make_client(routes),
        PROP,
        ["https://x.test/a"],
        (),
        token_provider=lambda: "t",
        today=today,
        sleep=no_sleep,
    )
    assert result.status == "failed"
    assert result.data["raw_inspections"]["https://x.test/a"]["inspectionResult"]
    assert ("gsc-not-indexed", "https://x.test/a") in result.evaluated


def test_robots_failure_makes_run_partial() -> None:
    ok = SourceResult("ok", "ok")
    assert run_status({"site": ok, "robots": failed("robots", "HTTP 503")}) == "PARTIAL"


def test_rollback_works_when_the_note_is_older_than_30_days(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg = ObsidianConfig(tmp_path / "vault", "Ops", "SEO-Weekly-")
    note = cfg.vault_dir / "Ops" / "SEO-Weekly-26.md"
    note.parent.mkdir(parents=True)
    note.write_text("# existing\n")
    old = time.time() - 40 * 86400
    os.utime(note, (old, old))
    real_replace = os.replace

    def corrupting_replace(src: str | Path, dst: str | Path) -> None:
        Path(src).write_text("corrupted")
        real_replace(src, dst)

    monkeypatch.setattr("seo_monitor.publish.os.replace", corrupting_replace)
    with pytest.raises(RuntimeError, match="read-back mismatch"):
        append_obsidian(cfg, "26", "## entry\n", tmp_path / "snap", git=FakeGit())
    assert note.read_text() == "# existing\n"
    assert len(list((tmp_path / "snap").glob("*.bak.*"))) == 1


def test_report_table_cells_are_escaped_and_truncated() -> None:
    summary = {
        "run_id": "r",
        "run_date_et": "2026-12-07",
        "started_at_et": "x",
        "status": "PARTIAL",
        "baseline": False,
        "findings": {"new": [], "persisting": [], "resolved": [], "unverified": []},
        "sources": {
            "site": {"status": "ok", "data": {}},
            "robots": {"status": "ok", "data": {}},
            "gsc": {"status": "not_configured", "data": {}},
            "bing": {
                "status": "ok",
                "data": {
                    "top_queries": [
                        {
                            "key": "a|b\nc" + "x" * 300,
                            "clicks": 0,
                            "impressions": 1,
                            "avg_position": 6,
                        }
                    ],
                    "top_pages": [],
                    "crawl_latest": {},
                },
            },
            "access_log": {"status": "not_configured", "data": {}},
        },
    }
    report = render_report(summary)
    row = next(line for line in report.splitlines() if line.startswith("| a/b"))
    assert row.count("|") == 5  # no extra column from the key
    assert len(row) < 200
