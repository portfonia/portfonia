from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

import httpx
import pytest

from seo_monitor.cli import main
from seo_monitor.config import Config, EmailConfig, ObsidianConfig
from seo_monitor.model import Finding, SourceResult, failed, not_configured
from seo_monitor.publish import append_obsidian
from seo_monitor.runner import execute, run_status
from seo_monitor.store import PriorFinding, compare


def f(rule: str, scope: str = "u") -> Finding:
    return Finding(rule, scope, {"x": 1})


def test_compare_baseline_new_persisting_resolved_unverified() -> None:
    base = compare(None, [f("a")], {("a", "u")}, "2026-12-01")
    assert base.baseline and [x.key for x in base.new] == [("a", "u")]

    prior = {
        ("a", "u"): PriorFinding("2026-11-01", {}),
        ("b", "u"): PriorFinding("2026-11-02", {}),
        ("c", "u"): PriorFinding("2026-11-03", {}),
    }
    out = compare(prior, [f("a"), f("d")], {("a", "u"), ("b", "u"), ("d", "u")}, "2026-12-08")
    assert [x.key for x in out.persisting] == [("a", "u")]
    assert out.first_seen[("a", "u")] == "2026-11-01"
    assert [x.key for x in out.new] == [("d", "u")]
    assert [x.key for x in out.resolved] == [("b", "u")]
    # "c" was not checked this run (e.g. its source failed): never resolved.
    assert [x.key for x in out.unverified] == [("c", "u")]
    assert out.first_seen[("c", "u")] == "2026-11-03"


def test_run_status() -> None:
    ok = SourceResult("site", "ok")
    assert run_status({"site": ok, "gsc": SourceResult("gsc", "ok")}) == "COMPLETE"
    assert run_status({"site": ok, "gsc": not_configured("gsc")}) == "PARTIAL"
    assert run_status({"site": ok, "gsc": failed("gsc", "x")}) == "PARTIAL"
    assert run_status({"site": failed("site", "x"), "gsc": SourceResult("gsc", "ok")}) == "FAILED"


def _cfg(tmp_path: Path, **kw: object) -> Config:
    return Config(
        site="https://example.test",
        state_dir=tmp_path / "state",
        brand_terms=("portfonia",),
        timeout_seconds=5,
        user_agent="t",
        **kw,  # type: ignore[arg-type]
    )


def _sources(
    site_findings: list[Finding], evaluated: set[tuple[str, str]], gsc_status: str = "ok"
) -> dict[str, SourceResult]:
    site = SourceResult(
        "site",
        "ok",
        findings=site_findings,
        evaluated=evaluated,
        data={"sitemap_url_count": 2, "fetched_ok": 2, "pages": []},
    )
    gsc = (
        SourceResult("gsc", "ok", data={"inspected": 2, "indexed": 2, "performance": {}})
        if gsc_status == "ok"
        else failed("gsc", "HTTP 403")
    )
    return {
        "site": site,
        "gsc": gsc,
        "bing": SourceResult("bing", "ok"),
        "access_log": SourceResult("access_log", "ok"),
    }


def test_execute_tracks_lifecycle_across_runs(tmp_path: Path) -> None:
    cfg = _cfg(tmp_path)
    client = httpx.Client(transport=httpx.MockTransport(lambda _r: httpx.Response(500)))
    plans = iter(
        [
            _sources(
                [f("url-noindex", "/a"), f("url-title-missing", "/b")],
                {("url-noindex", "/a"), ("url-title-missing", "/b")},
            ),
            # /a fixed and re-checked; /b not re-checked this time.
            _sources([], {("url-noindex", "/a")}, gsc_status="failed"),
        ]
    )

    def collect(_c: Config, _h: httpx.Client, _n: datetime) -> dict[str, SourceResult]:
        return next(plans)

    status1, s1 = execute(cfg, publish=False, client=client, collect=collect)
    assert status1 == "COMPLETE" and s1["baseline"] and len(s1["findings"]["new"]) == 2
    status2, s2 = execute(cfg, publish=False, client=client, collect=collect)
    assert status2 == "PARTIAL"
    assert [x["scope"] for x in s2["findings"]["resolved"]] == ["/a"]
    assert [x["scope"] for x in s2["findings"]["unverified"]] == ["/b"]
    latest = cfg.state_dir / "latest"
    summary = json.loads((latest / "summary.json").read_text())
    assert summary["schema_version"] == 1 and summary["run_id"] == s2["run_id"]
    assert (latest / "report.md").read_text().startswith("# Portfonia SEO weekly")
    assert oct((latest / "summary.json").stat().st_mode & 0o777) == "0o644"


def test_publish_steps_are_independent_and_secret_free(tmp_path: Path) -> None:
    key = tmp_path / "resend.key"
    key.write_text("SENTINEL-RESEND\n")
    vault = tmp_path / "vault"
    cfg = _cfg(
        tmp_path,
        email=EmailConfig(key, "from@example.test", "to@example.test"),
        obsidian=ObsidianConfig(vault, "Ops", "SEO-Weekly-"),  # not a git repo: fails
    )
    sent: list[httpx.Request] = []

    def resend(request: httpx.Request) -> httpx.Response:
        sent.append(request)
        return httpx.Response(200, json={"id": "msg-1"})

    client = httpx.Client(transport=httpx.MockTransport(resend))
    _, summary = execute(
        cfg,
        publish=True,
        client=client,
        collect=lambda *_: _sources([], set()),
    )
    assert summary["publish"]["obsidian"]["status"] == "failed"
    assert summary["publish"]["email"] == {"status": "ok", "id": "msg-1"}
    assert sent[0].headers["authorization"] == "Bearer SENTINEL-RESEND"
    for path in (cfg.state_dir).rglob("*"):
        if path.is_file() and path.suffix in {".json", ".md", ".sqlite"}:
            assert b"SENTINEL-RESEND" not in path.read_bytes(), path


class FakeGit:
    def __init__(self) -> None:
        self.calls: list[list[str]] = []

    def __call__(self, args: list[str], _cwd: Path) -> None:
        self.calls.append(args)


def test_obsidian_creates_yearly_note_then_appends(tmp_path: Path) -> None:
    cfg = ObsidianConfig(tmp_path / "vault", "Hermes/Op Report", "SEO-Weekly-")
    git = FakeGit()
    rel = append_obsidian(cfg, "26", "## 2026-12-07 - PARTIAL\n\n- a\n", tmp_path / "snap", git=git)
    note = cfg.vault_dir / rel
    assert rel == "Hermes/Op Report/SEO-Weekly-26.md"
    assert note.read_text().startswith("# Portfonia SEO weekly 2026\n\n## 2026-12-07")
    append_obsidian(cfg, "26", "## 2026-12-14 - COMPLETE\n", tmp_path / "snap", git=git)
    text = note.read_text()
    assert text.index("2026-12-07") < text.index("2026-12-14")
    assert len(list((tmp_path / "snap").glob("*.bak.*"))) == 1
    assert ["push", "-q"] in git.calls and git.calls[0] == ["pull", "--ff-only", "-q"]


def test_obsidian_rollback_on_readback_mismatch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg = ObsidianConfig(tmp_path / "vault", "Ops", "SEO-Weekly-")
    note = cfg.vault_dir / "Ops" / "SEO-Weekly-26.md"
    note.parent.mkdir(parents=True)
    note.write_text("# existing\n")
    import os

    real_replace = os.replace

    def corrupting_replace(src: str | Path, dst: str | Path) -> None:
        Path(src).write_text("corrupted")
        real_replace(src, dst)

    monkeypatch.setattr("seo_monitor.publish.os.replace", corrupting_replace)
    with pytest.raises(RuntimeError, match="read-back mismatch"):
        append_obsidian(cfg, "26", "## entry\n", tmp_path / "snap", git=FakeGit())
    assert note.read_text() == "# existing\n"


def test_obsidian_refuses_empty_entry_and_empty_existing_note(tmp_path: Path) -> None:
    cfg = ObsidianConfig(tmp_path / "vault", "Ops", "SEO-Weekly-")
    with pytest.raises(ValueError):
        append_obsidian(cfg, "26", "  \n", tmp_path / "snap", git=FakeGit())
    note = cfg.vault_dir / "Ops" / "SEO-Weekly-26.md"
    note.parent.mkdir(parents=True)
    note.write_text("")
    with pytest.raises(RuntimeError, match="empty"):
        append_obsidian(cfg, "26", "## entry\n", tmp_path / "snap", git=FakeGit())


def test_cli_exit_codes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    assert main(["run", "--config", str(tmp_path / "missing.json")]) == 2
    cfg_path = tmp_path / "c.json"
    cfg_path.write_text(
        json.dumps({"site": "https://example.test", "state_dir": str(tmp_path / "s")})
    )
    import seo_monitor.cli as cli

    for status, code in (("COMPLETE", 0), ("PARTIAL", 1), ("FAILED", 2)):
        monkeypatch.setattr(
            cli,
            "execute",
            lambda _cfg, publish, _s=status: (_s, {"run_id": "r", "findings": {}, "sources": {}}),
        )
        assert main(["run", "--no-publish", "--config", str(cfg_path)]) == code
