"""Command line: ``python -m seo_monitor run|doctor [--config PATH]``.

Exit codes: 0 COMPLETE, 1 PARTIAL, 2 FAILED (``doctor``: 0 all checks pass,
2 otherwise). A configuration error exits 2.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from seo_monitor.config import DEFAULT_CONFIG, ConfigError, load_config
from seo_monitor.runner import EXIT_CODES, doctor, execute


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="seo_monitor", description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("run", "doctor"):
        cmd = sub.add_parser(name)
        cmd.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
        if name == "run":
            cmd.add_argument(
                "--no-publish",
                action="store_true",
                help="write run files only; no Obsidian note, no email",
            )
    args = parser.parse_args(argv)
    try:
        cfg = load_config(args.config)
    except ConfigError as exc:
        print(f"[ERR] {exc}", file=sys.stderr)
        return 2
    if args.command == "doctor":
        checks = doctor(cfg)
        for label, ok, detail in checks:
            print(f"[{'OK' if ok else 'ERR'}] {label}: {detail}")
        return 0 if all(ok for _, ok, _ in checks) else 2
    status, summary = execute(cfg, publish=not args.no_publish)
    counts = {k: len(v) for k, v in summary["findings"].items()}
    print(f"[i] run {summary['run_id']} status {status} findings {counts}")
    for name, src in summary["sources"].items():
        marker = "OK" if src["status"] == "ok" else "!"
        print(f"[{marker}] {name}: {src['status']} {src.get('error') or ''}".rstrip())
    for step, res in summary.get("publish", {}).items():
        marker = "OK" if res.get("status") == "ok" else "!"
        print(f"[{marker}] publish {step}: {res.get('status')} {res.get('error') or ''}".rstrip())
    return EXIT_CODES[status]
