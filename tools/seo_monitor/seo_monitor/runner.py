"""One monitor run: collect, compare, store, publish."""

from __future__ import annotations

import uuid
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

import httpx

from seo_monitor import SCHEMA_VERSION
from seo_monitor.access_log import collect_access_log
from seo_monitor.bing import collect_bing
from seo_monitor.config import Config, read_secret
from seo_monitor.gsc import collect_gsc, service_account_token
from seo_monitor.model import Finding, SourceResult, failed, not_configured
from seo_monitor.publish import append_obsidian, send_email, write_run_files
from seo_monitor.report import render_obsidian_entry, render_report
from seo_monitor.site import collect_site
from seo_monitor.store import Comparison, Store, compare

ET = ZoneInfo("America/New_York")
EXIT_CODES = {"COMPLETE": 0, "PARTIAL": 1, "FAILED": 2}


def run_status(sources: dict[str, SourceResult]) -> str:
    if sources["site"].status != "ok":
        return "FAILED"
    if any(s.status != "ok" for s in sources.values()):
        return "PARTIAL"
    return "COMPLETE"


def _finding_dict(f: Finding, comparison: Comparison) -> dict[str, Any]:
    return {
        "rule_id": f.rule_id,
        "scope": f.scope,
        "first_seen": comparison.first_seen[f.key],
        "detail": f.detail,
    }


def collect_all(cfg: Config, client: httpx.Client, now: datetime) -> dict[str, SourceResult]:
    site, robots = collect_site(client, cfg.site)
    urls = [p["url"] for p in site.data.get("pages", [])]

    if cfg.gsc is None:
        gsc = not_configured("gsc")
    elif not urls:
        gsc = failed("gsc", "skipped: no sitemap URLs")
    else:
        credentials = cfg.gsc.credentials_file
        gsc = collect_gsc(
            client,
            cfg.gsc.property,
            urls,
            cfg.brand_terms,
            token_provider=lambda: service_account_token(credentials),
            today=now.date(),
        )

    if cfg.bing is None:
        bing = not_configured("bing")
    else:
        try:
            key = read_secret(cfg.bing.api_key_file)
        except (OSError, ValueError) as exc:
            bing = failed("bing", type(exc).__name__)
        else:
            bing = collect_bing(client, cfg.bing.site_url, key)

    if cfg.access_log is None:
        access = not_configured("access_log")
    else:
        access = collect_access_log(
            cfg.access_log, urlsplit(cfg.site).hostname or "", now.timestamp()
        )
    return {"site": site, "robots": robots, "gsc": gsc, "bing": bing, "access_log": access}


def execute(
    cfg: Config,
    *,
    publish: bool = True,
    client: httpx.Client | None = None,
    collect: Callable[[Config, httpx.Client, datetime], dict[str, SourceResult]] = collect_all,
) -> tuple[str, dict[str, Any]]:
    started = datetime.now(tz=ET)
    run_date = started.date().isoformat()
    run_id = f"{started.strftime('%Y%m%dT%H%M%S')}-{uuid.uuid4().hex[:6]}"
    store = Store(cfg.state_dir / "state.sqlite")
    store.start_run(run_id, started.isoformat())
    own_client = client is None
    http = client or httpx.Client(
        timeout=cfg.timeout_seconds, headers={"user-agent": cfg.user_agent}, follow_redirects=False
    )
    try:
        sources: dict[str, SourceResult] = collect(cfg, http, started)
        findings: list[Finding] = []
        evaluated: set[tuple[str, str]] = set()
        for src in sources.values():
            findings.extend(src.findings)
            evaluated |= src.evaluated
        comparison = compare(store.previous_open(run_id), findings, evaluated, run_date)
        status = run_status(sources)
        run_dir = cfg.state_dir / "runs" / f"{run_date}-{run_id}"
        summary: dict[str, Any] = {
            "schema_version": SCHEMA_VERSION,
            "run_id": run_id,
            "run_date_et": run_date,
            "started_at_et": started.strftime("%Y-%m-%d %H:%M"),
            "status": status,
            "baseline": comparison.baseline,
            "sources": {
                name: {
                    "status": s.status,
                    "error": s.error,
                    "data": {
                        k: v for k, v in s.data.items() if k not in {"pages", "raw_inspections"}
                    },
                }
                for name, s in sources.items()
            },
            "findings": {
                state: [_finding_dict(f, comparison) for f in items]
                for state, items in (
                    ("new", comparison.new),
                    ("persisting", comparison.persisting),
                    ("resolved", comparison.resolved),
                    ("unverified", comparison.unverified),
                )
            },
            "publish": {},
        }
        report_md = render_report(summary)
        files = {
            "summary.json": summary,
            "findings.json": {"schema_version": SCHEMA_VERSION, **summary["findings"]},
            "pages.json": {
                "schema_version": SCHEMA_VERSION,
                "pages": sources["site"].data.get("pages", []),
            },
            "gsc_raw.json": {
                "schema_version": SCHEMA_VERSION,
                "inspections": sources["gsc"].data.get("raw_inspections", {}),
            },
            "access_summary.json": {
                "schema_version": SCHEMA_VERSION,
                **sources["access_log"].data,
            },
        }
        write_run_files(run_dir, files, report_md)
        if publish:
            summary["publish"] = _publish(cfg, http, summary, run_dir, report_md, started)
            write_run_files(run_dir, {"summary.json": summary}, report_md)
        store.finish_run(
            run_id,
            datetime.now(tz=ET).isoformat(),
            status,
            str(run_dir),
            comparison,
            [(n, s.status, s.error) for n, s in sources.items()],
        )
        return status, summary
    finally:
        store.close()
        if own_client:
            http.close()


def _publish(
    cfg: Config,
    client: httpx.Client,
    summary: dict[str, Any],
    run_dir: Path,
    report_md: str,
    started: datetime,
) -> dict[str, Any]:
    results: dict[str, Any] = {}
    if cfg.obsidian is None:
        results["obsidian"] = {"status": "not_configured"}
    else:
        try:
            rel = append_obsidian(
                cfg.obsidian,
                started.strftime("%y"),
                render_obsidian_entry(summary, str(run_dir), report_md),
                cfg.state_dir / "vault-snapshots",
            )
            results["obsidian"] = {"status": "ok", "note": rel}
        except Exception as exc:  # report, never abort the other steps
            results["obsidian"] = {
                "status": "failed",
                "error": f"{type(exc).__name__}: {exc}"[:300],
            }
    if cfg.email is None:
        results["email"] = {"status": "not_configured"}
    else:
        subject = f"Portfonia SEO weekly - {summary['run_date_et']} ({summary['status']})"
        try:
            message_id = send_email(client, cfg.email, subject, report_md)
            results["email"] = {"status": "ok", "id": message_id}
        except Exception as exc:
            results["email"] = {"status": "failed", "error": f"{type(exc).__name__}"}
    return results


def doctor(cfg: Config) -> list[tuple[str, bool, str]]:
    checks: list[tuple[str, bool, str]] = []
    with httpx.Client(timeout=cfg.timeout_seconds, headers={"user-agent": cfg.user_agent}) as c:
        for doc in ("/robots.txt", "/sitemap.xml"):
            try:
                status = c.get(cfg.site + doc).status_code
                checks.append((f"GET {doc}", status == 200, f"HTTP {status}"))
            except httpx.HTTPError as exc:
                checks.append((f"GET {doc}", False, type(exc).__name__))
    try:
        cfg.state_dir.mkdir(parents=True, exist_ok=True)
        probe = cfg.state_dir / ".doctor-probe"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
        checks.append(("state_dir writable", True, str(cfg.state_dir)))
    except OSError as exc:
        checks.append(("state_dir writable", False, type(exc).__name__))
    key_files: list[tuple[str, Path | None]] = [
        ("gsc credentials", cfg.gsc.credentials_file if cfg.gsc else None),
        ("bing api key", cfg.bing.api_key_file if cfg.bing else None),
        ("access-log ssh key", cfg.access_log.ssh_key if cfg.access_log else None),
        ("email api key", cfg.email.api_key_file if cfg.email else None),
    ]
    for label, path in key_files:
        if path is None:
            checks.append((label, True, "not configured"))
        else:
            checks.append((label, path.is_file(), "present" if path.is_file() else "missing"))
    if cfg.gsc is not None and cfg.gsc.credentials_file.is_file():
        try:
            service_account_token(cfg.gsc.credentials_file)
            checks.append(("gsc token", True, "ok"))
        except Exception as exc:
            checks.append(("gsc token", False, type(exc).__name__))
    if cfg.obsidian is not None:
        ok = (cfg.obsidian.vault_dir / ".git").exists()
        checks.append(("vault checkout", ok, "git checkout" if ok else "not a git checkout"))
    return checks
