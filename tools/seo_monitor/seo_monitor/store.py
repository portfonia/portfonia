"""SQLite history and run-to-run comparison of findings."""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from seo_monitor.model import Finding

SCHEMA = """
CREATE TABLE IF NOT EXISTS runs (
    run_id TEXT PRIMARY KEY,
    started_at TEXT NOT NULL,
    finished_at TEXT,
    status TEXT,
    run_dir TEXT
);
CREATE TABLE IF NOT EXISTS findings (
    run_id TEXT NOT NULL REFERENCES runs(run_id),
    rule_id TEXT NOT NULL,
    scope TEXT NOT NULL,
    state TEXT NOT NULL,
    first_seen TEXT NOT NULL,
    detail_json TEXT NOT NULL,
    PRIMARY KEY (run_id, rule_id, scope)
);
CREATE TABLE IF NOT EXISTS source_results (
    run_id TEXT NOT NULL REFERENCES runs(run_id),
    source TEXT NOT NULL,
    status TEXT NOT NULL,
    error TEXT,
    PRIMARY KEY (run_id, source)
);
"""
OPEN_STATES = ("new", "persisting", "unverified")


@dataclass
class PriorFinding:
    first_seen: str
    detail: dict[str, Any]


@dataclass
class Comparison:
    new: list[Finding] = field(default_factory=list)
    persisting: list[Finding] = field(default_factory=list)
    resolved: list[Finding] = field(default_factory=list)
    unverified: list[Finding] = field(default_factory=list)
    first_seen: dict[tuple[str, str], str] = field(default_factory=dict)
    baseline: bool = False


def compare(
    previous: dict[tuple[str, str], PriorFinding] | None,
    current: list[Finding],
    evaluated: set[tuple[str, str]],
    run_date: str,
) -> Comparison:
    """Classify findings against the previous run's open set.

    A previous finding that is absent now counts as resolved only if its
    check actually ran this run; otherwise it stays open as unverified.
    """
    out = Comparison(baseline=previous is None)
    prior = previous or {}
    seen: set[tuple[str, str]] = set()
    for finding in current:
        if finding.key in seen:
            continue
        seen.add(finding.key)
        if finding.key in prior:
            out.persisting.append(finding)
            out.first_seen[finding.key] = prior[finding.key].first_seen
        else:
            out.new.append(finding)
            out.first_seen[finding.key] = run_date
    for key, old in sorted(prior.items()):
        if key in seen:
            continue
        carried = Finding(key[0], key[1], old.detail)
        out.first_seen[key] = old.first_seen
        (out.resolved if key in evaluated else out.unverified).append(carried)
    return out


class Store:
    def __init__(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(path)
        self.conn.executescript(SCHEMA)

    def close(self) -> None:
        self.conn.close()

    def previous_open(self, run_id: str) -> dict[tuple[str, str], PriorFinding] | None:
        row = self.conn.execute(
            "SELECT run_id FROM runs WHERE run_id != ? AND finished_at IS NOT NULL "
            "ORDER BY started_at DESC LIMIT 1",
            (run_id,),
        ).fetchone()
        if row is None:
            return None
        rows = self.conn.execute(
            "SELECT rule_id, scope, first_seen, detail_json FROM findings "
            f"WHERE run_id = ? AND state IN ({','.join('?' * len(OPEN_STATES))})",
            (row[0], *OPEN_STATES),
        ).fetchall()
        return {(r[0], r[1]): PriorFinding(r[2], json.loads(r[3])) for r in rows}

    def start_run(self, run_id: str, started_at: str) -> None:
        self.conn.execute(
            "INSERT INTO runs (run_id, started_at) VALUES (?, ?)", (run_id, started_at)
        )
        self.conn.commit()

    def finish_run(
        self,
        run_id: str,
        finished_at: str,
        status: str,
        run_dir: str,
        comparison: Comparison,
        sources: list[tuple[str, str, str | None]],
    ) -> None:
        with self.conn:
            for state, items in (
                ("new", comparison.new),
                ("persisting", comparison.persisting),
                ("resolved", comparison.resolved),
                ("unverified", comparison.unverified),
            ):
                self.conn.executemany(
                    "INSERT INTO findings VALUES (?, ?, ?, ?, ?, ?)",
                    [
                        (
                            run_id,
                            f.rule_id,
                            f.scope,
                            state,
                            comparison.first_seen[f.key],
                            json.dumps(f.detail, sort_keys=True, default=str),
                        )
                        for f in items
                    ],
                )
            self.conn.executemany(
                "INSERT INTO source_results VALUES (?, ?, ?, ?)",
                [(run_id, name, status_, error) for name, status_, error in sources],
            )
            self.conn.execute(
                "UPDATE runs SET finished_at = ?, status = ?, run_dir = ? WHERE run_id = ?",
                (finished_at, status, run_dir, run_id),
            )
