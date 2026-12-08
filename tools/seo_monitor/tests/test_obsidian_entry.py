"""The Obsidian entry carries the full report in a collapsed callout, so the
note is readable on any device without access to the agent host."""

from __future__ import annotations

from typing import Any

from seo_monitor.report import render_obsidian_entry


def _summary() -> dict[str, Any]:
    return {
        "run_id": "r",
        "run_date_et": "2026-12-14",
        "started_at_et": "x",
        "status": "PARTIAL",
        "baseline": False,
        "findings": {"new": [], "persisting": [], "resolved": [], "unverified": []},
        "sources": {
            "site": {"status": "ok", "data": {"sitemap_url_count": 56, "fetched_ok": 56}},
            "robots": {"status": "ok", "data": {}},
            "gsc": {"status": "failed", "data": {}},
            "bing": {"status": "ok", "data": {}},
            "access_log": {"status": "ok", "data": {}},
        },
    }


REPORT = "# Portfonia SEO weekly - 2026-12-14\n\nRun `r`.\n\n## Sources\n\n| a | b |\n"


def test_full_report_is_embedded_in_a_collapsed_callout() -> None:
    entry = render_obsidian_entry(_summary(), "/var/lib/portfonia-seo/runs/x", REPORT)
    lines = entry.splitlines()
    start = lines.index("> [!note]- Full report")
    body = lines[start + 1 :]
    # Every report line after the title is inside the callout ("> " or a bare ">").
    callout = [line for line in body if line.startswith(">")]
    assert "> ## Sources" in callout
    assert "> | a | b |" in callout
    assert ">" in callout  # blank report lines stay inside the callout
    # The report's own H1 title is not repeated inside the entry.
    assert "> # Portfonia SEO weekly - 2026-12-14" not in callout


def test_host_path_is_kept_as_a_secondary_line() -> None:
    entry = render_obsidian_entry(_summary(), "/var/lib/portfonia-seo/runs/x", REPORT)
    assert "/var/lib/portfonia-seo/runs/x/report.md" in entry
    assert "- Full report:" not in entry
