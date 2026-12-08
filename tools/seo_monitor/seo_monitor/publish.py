"""Publishing: run files, the yearly Obsidian note, and the email."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx

from seo_monitor.config import EmailConfig, ObsidianConfig, read_secret
from seo_monitor.net import request_with_retry

RESEND_URL = "https://api.resend.com/emails"
SNAPSHOT_DAYS = 30

Git = Callable[[list[str], Path], None]


def _atomic_write(path: Path, text: str, mode: int = 0o644) -> None:
    tmp = path.with_name(f".{path.name}.tmp-{os.getpid()}")
    tmp.write_text(text, encoding="utf-8")
    tmp.chmod(mode)
    os.replace(tmp, path)


def write_run_files(run_dir: Path, files: dict[str, Any], report_md: str) -> None:
    """Write one run's JSON and Markdown, then repoint ``latest``."""
    run_dir.mkdir(parents=True, exist_ok=True)
    run_dir.chmod(0o755)
    for name, payload in files.items():
        _atomic_write(run_dir / name, json.dumps(payload, indent=2, sort_keys=True, default=str))
    _atomic_write(run_dir / "report.md", report_md)
    latest = run_dir.parent.parent / "latest"
    tmp_link = latest.with_name(".latest.tmp")
    if tmp_link.is_symlink() or tmp_link.exists():
        tmp_link.unlink()
    tmp_link.symlink_to(run_dir)
    os.replace(tmp_link, latest)


def default_git(args: list[str], cwd: Path) -> None:
    completed = subprocess.run(
        ["git", *args], cwd=cwd, capture_output=True, text=True, timeout=120, check=False
    )
    if completed.returncode != 0:
        raise RuntimeError(f"git {args[0]} failed: {completed.stderr.strip()[:200]}")


def _prune_snapshots(snap_dir: Path, now: float) -> None:
    for item in snap_dir.glob("*.bak.*"):
        if now - item.stat().st_mtime > SNAPSHOT_DAYS * 86400:
            item.unlink()


def append_obsidian(
    cfg: ObsidianConfig,
    year_2d: str,
    entry: str,
    snapshot_dir: Path,
    *,
    git: Git = default_git,
    now: float | None = None,
) -> str:
    """Append ``entry`` to the year's note; returns the note's vault-relative path.

    The write is atomic with a snapshot of the original, verified by read-back
    and rolled back on mismatch. Then commit and push (one rebase retry).
    """
    if not entry.strip():
        raise ValueError("refusing to append an empty entry")
    vault = cfg.vault_dir
    rel = f"{cfg.note_dir}/{cfg.note_prefix}{year_2d}.md"
    note = vault / rel
    git(["pull", "--ff-only", "-q"], vault)
    note.parent.mkdir(parents=True, exist_ok=True)
    existed = note.exists()
    original = note.read_text(encoding="utf-8") if existed else ""
    if existed and not original.strip():
        raise RuntimeError(f"{rel} exists but is empty; refusing to write")
    header = "" if existed else f"# Portfonia SEO weekly 20{year_2d}\n\n"
    new_text = (original.rstrip("\n") + "\n\n" if existed else header) + entry
    snapshot: Path | None = None
    if existed:
        snapshot_dir.mkdir(parents=True, exist_ok=True)
        stamp = time.strftime("%Y%m%d-%H%M%S")
        snapshot = snapshot_dir / f"{note.name}.bak.{stamp}"
        shutil.copy2(note, snapshot)
        _prune_snapshots(snapshot_dir, now if now is not None else time.time())
    _atomic_write(note, new_text, mode=note.stat().st_mode & 0o777 if existed else 0o644)
    if note.read_text(encoding="utf-8") != new_text:
        if snapshot is not None:
            shutil.copy2(snapshot, note)
        else:
            note.unlink()
        raise RuntimeError(f"read-back mismatch on {rel}; restored")
    git(["add", "--", rel], vault)
    git(
        [
            "commit",
            "-q",
            "-m",
            f"Portfonia SEO weekly: {entry.splitlines()[0].lstrip('# ')}",
            "--",
            rel,
        ],
        vault,
    )
    try:
        git(["push", "-q"], vault)
    except RuntimeError:
        git(["pull", "--rebase", "-q"], vault)
        git(["push", "-q"], vault)
    return rel


def send_email(client: httpx.Client, cfg: EmailConfig, subject: str, body: str) -> str:
    key = read_secret(cfg.api_key_file)
    response = request_with_retry(
        client,
        "POST",
        RESEND_URL,
        headers={"authorization": f"Bearer {key}"},
        json={"from": cfg.sender, "to": [cfg.recipient], "subject": subject, "text": body},
    )
    if response.status_code not in (200, 201):
        raise RuntimeError(f"Resend HTTP {response.status_code}")
    message_id = response.json().get("id")
    return str(message_id)
