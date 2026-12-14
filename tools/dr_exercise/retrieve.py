"""Read selected restic files. Use only in the private, bounded staging unit."""

import argparse
import base64
from datetime import datetime, timezone
import glob
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import subprocess
import tempfile

BASE = os.getenv("DR_SNAPSHOT_ROOT", "/fixture/mirror/portfonia")
STAGE = os.getenv("DR_STAGE", "files/fixture/staging/")
META = ["db/meta.json", STAGE + "manifest.json", STAGE + "commands/portfonia-git.txt"]
APP = os.getenv("DR_APP", "files/fixture/app/")


def freshness(stamp: str, now: datetime) -> None:
    stamp = re.sub(r"(\.\d{6})\d+", r"\1", stamp)
    age = (now - datetime.fromisoformat(stamp.replace("Z", "+00:00"))).total_seconds()
    if not 0 <= age <= 36 * 3600:
        raise ValueError("Stale or future recovery point")


def safe(name: str) -> None:
    p = PurePosixPath(name)
    if (
        not p.parts
        or p.is_absolute()
        or ".." in p.parts
        or str(p) != name
        or any(c in name for c in ("\\", "\n", "\r", "\0"))
    ):
        raise ValueError("Unsafe path")


def verify(root: Path, now: datetime, *, metadata_only: bool = False) -> None:
    meta = json.loads((root / META[0]).read_text())
    manifest = json.loads((root / META[1]).read_text())
    freshness(meta["time_created"], now)
    freshness(manifest["generated_at"], now)
    git = (root / META[2]).read_bytes()
    if [len(git), hashlib.sha256(git).hexdigest()] != manifest["files"][
        "commands/portfonia-git.txt"
    ] or b"\n# exit 0\n" not in git:
        raise ValueError("Bad staging record")
    name = meta["object"]
    if not re.fullmatch(r"[A-Za-z0-9_-]+\.dump", name):
        raise ValueError("Unexpected dump name")
    if not isinstance(meta["size_bytes"], int) or meta["size_bytes"] < 5:
        raise ValueError("Invalid archive size")
    if metadata_only:
        return
    path = root / "db" / name
    if path.stat().st_size != meta["size_bytes"]:
        raise ValueError("Wrong dump length")
    with path.open("rb") as f:
        if f.read(5) != b"PGDMP":
            raise ValueError("Not a PostgreSQL archive")
        f.seek(0)
        digest = hashlib.md5(usedforsecurity=False)
        for block in iter(lambda: f.read(1024 * 1024), b""):
            digest.update(block)
    md5 = meta.get("md5")
    if md5 and "-" not in md5:
        if base64.b64encode(digest.digest()).decode() != md5:
            raise ValueError("Dump checksum mismatch")
    elif not meta.get("etag"):
        raise ValueError("Missing object evidence")


def read_repo(*args: str) -> bytes:
    return subprocess.check_output(
        ["restic", "--no-lock", "--no-cache", *args], timeout=900
    )


def retrieve(sid: str, dest: Path, names: list[str], limit: int, now: datetime) -> None:
    if not re.fullmatch("[0-9a-f]{64}", sid) or dest.exists() or not names:
        raise ValueError("Use a full snapshot ID, new target and nonempty selection")
    if not BASE.startswith("/") or not STAGE.endswith("/") or not APP.endswith("/"):
        raise ValueError("Invalid private layout")
    for item in (BASE[1:], STAGE[:-1], APP[:-1]):
        safe(item)
    snaps = json.loads(
        read_repo(
            "snapshots",
            "--host",
            os.getenv("DR_HOST", "exercise-host"),
            "--tag",
            os.getenv("DR_TAG", "exercise-tag"),
            "--json",
        )
    )
    snap = next(x for x in snaps if x["id"] == sid)
    freshness(snap["time"], now)
    index = {}
    for line in read_repo("ls", "--recursive", "--json", sid, BASE).splitlines():
        node = json.loads(line)
        if "path" in node and "type" in node:
            index[node["path"]] = node
    args = []
    size = 0
    for name in names:
        safe(name)
        path = PurePosixPath(BASE, name)
        node = index[str(path)]
        if node["type"] != "file" or any(
            index.get(str(p), {}).get("type") != "dir"
            for p in path.parents
            if str(p).startswith(BASE)
        ):
            raise ValueError("Not an ordinary snapshot file")
        size += ((node["size"] + 4095) // 4096) * 4096
        args.extend(["--include", glob.escape(str(path))])
    if size > limit or size > shutil.disk_usage(dest.parent).free:
        raise ValueError("Staging budget exceeded")
    with tempfile.TemporaryDirectory(dir=dest.parent) as tmp:
        read_repo("restore", sid, "--target", tmp, "--verify", *args)
        root = Path(tmp) / BASE[1:]
        actual = set()
        for entry in Path(tmp).rglob("*"):
            if entry.is_symlink() or not (entry.is_dir() or entry.is_file()):
                raise ValueError("Unexpected entry")
            if entry.is_file():
                actual.add(entry.relative_to(root).as_posix())
        if actual != set(names):
            raise ValueError("Selection mismatch")
        if set(names) == set(META):
            verify(root, now, metadata_only=True)
        elif any(n.endswith(".dump") for n in names):
            verify(root, now)
        root.rename(dest)


def check_staging(parent: Path) -> None:
    cg = next(
        line[3:]
        for line in Path("/proc/self/cgroup").read_text().splitlines()
        if line.startswith("0::")
    )
    unit = Path("/sys/fs/cgroup") / cg.lstrip("/")
    if (unit / "memory.swap.max").read_text().strip() != "0" or int(
        (unit / "memory.max").read_text()
    ) > 1024**3:
        raise ValueError("Need bounded no-swap unit")
    if (
        parent.is_symlink()
        or parent.stat().st_uid != os.getuid()
        or parent.stat().st_mode & 0o077
    ):
        raise ValueError("Need private staging directory")
    fs = subprocess.check_output(
        ["findmnt", "-n", "-o", "FSTYPE", "-T", str(parent)], text=True
    )
    if fs.strip() != "tmpfs":
        raise ValueError("Need tmpfs")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("snapshot")
    parser.add_argument("target", type=Path)
    parser.add_argument("--limit-mib", type=int, required=True)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--metadata", action="store_true")
    group.add_argument("--code-list", type=Path)
    group.add_argument("--dump")
    a = parser.parse_args()
    os.umask(0o077)
    check_staging(a.target.parent)
    names = META.copy()
    if a.code_list:
        paths = a.code_list.read_text().splitlines()
        for name in paths:
            safe(name)
            if any(
                x.startswith(".env") or x in {".git", ".data", "node_modules", ".venv"}
                for x in PurePosixPath(name).parts
            ) or not (
                name.startswith(("backend/", "frontend/"))
                or name in {"Caddyfile", "docker-compose.yml"}
            ):
                parser.error("Unexpected build input")
        names = [APP + n for n in paths]
    if a.dump:
        if not re.fullmatch(r"[A-Za-z0-9_-]+\.dump", a.dump):
            parser.error("Invalid archive name")
        names += ["db/" + a.dump]
    retrieve(
        a.snapshot, a.target, names, a.limit_mib * 1024**2, datetime.now(timezone.utc)
    )
    print("Verified", len(names), "selected files")


if __name__ == "__main__":
    main()
