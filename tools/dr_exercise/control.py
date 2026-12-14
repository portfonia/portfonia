"""NAS-side P1 ledger. No implicit cloud actions. Evidence is an operator attestation."""

import argparse
import fcntl
import json
import os
import re
import time
from decimal import Decimal
from pathlib import Path

STEPS = ("T0", "T1", "SEALED", "T2", "T3", "T4", "CLOSED", "T5")
GATES = {
    "T0": "approved",
    "T1": "inventory-copied",
    "SEALED": "outbound-denied",
    "T2": "restore-matched",
    "T3": "http-healthy",
    "T4": "phone-both-pass",
    "CLOSED": "access-revoked",
    "T5": "zero-residue",
}


def deadlines(first: dict[str, object]) -> tuple[int, int]:
    start = int(str(first["at"]))
    release = min(start + 7200, int(str(first.get("approved_end", start + 7200))))
    return release - 1200, release


def advance(history: list[dict[str, object]], step: str, now: int) -> None:
    if not history:
        if step != "T0":
            raise ValueError("Start at T0")
        return
    last = str(history[-1]["stage"])
    if now < float(str(history[-1]["at"])):
        raise ValueError("Clock moved backwards")
    if last == "T5" or (
        step != "CLOSED" and STEPS.index(step) != STEPS.index(last) + 1
    ):
        raise ValueError("Invalid transition")
    if step == last:
        raise ValueError("Already recorded")
    if step not in ("CLOSED", "T5") and now >= deadlines(history[0])[0]:
        raise ValueError("Expired: close access and recover resources")


def report(history: list[dict[str, object]], now: int) -> dict[str, object]:
    times = {str(row["stage"]): int(str(row["at"])) for row in history}
    start = times["T0"]
    cutoff, release = deadlines(history[0])
    end = times.get("T5", now)
    return {
        "stage": history[-1]["stage"],
        "close_by_utc_epoch": cutoff,
        "release_by_utc_epoch": release,
        "elapsed_s": end - start,
        "overrun_s": max(0, end - release),
        "synthetic_recovery_s": times["T4"] - start if "T4" in times else None,
        "cleanup_s": end - times["CLOSED"] if "CLOSED" in times else None,
        "released": "T5" in times,
    }


def costs(cpu_s: int, volume_s: int, bill: Path | None) -> dict[str, object]:
    if min(cpu_s, volume_s) < 0:
        raise ValueError("Negative duration")
    result: dict[str, object] = {
        "ocpu_h": cpu_s / 3600,
        "ram_gb_h": cpu_s * 6 / 3600,
        "boot_gb_h": volume_s * 47 / 3600,
        "net_usd": None,
    }
    if bill:
        items = json.loads(bill.read_text())
        if set(items) != {"compute", "storage", "network", "other"}:
            raise ValueError("Incomplete bill")
        values = [Decimal(str(v)) for v in items.values()]
        if not all(v.is_finite() for v in values):
            raise ValueError("Non-finite amount")
        result.update(net_usd=str(sum(values)), items=items)
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("action", choices=[*STEPS, "status", "cost"])
    parser.add_argument("--confirm")
    parser.add_argument("--approved-end", type=int)
    parser.add_argument("--deadline", type=int)
    parser.add_argument("--cpu-seconds", type=int)
    parser.add_argument("--volume-seconds", type=int)
    parser.add_argument("--bill", type=Path)
    a = parser.parse_args()
    d = a.directory
    if not re.fullmatch(r"dr-\d{8}-\d{2}", d.name):
        parser.error("Invalid run directory")
    os.umask(0o077)
    if a.action in STEPS and a.confirm != GATES[a.action]:
        parser.error("Confirm only after verifying: " + GATES[a.action])
    if a.action == "T0":
        if not a.approved_end or a.approved_end <= int(time.time()) + 1200:
            parser.error("Supply approved release epoch with cleanup reserve")
        d.mkdir(mode=0o700)
    if d.is_symlink() or d.stat().st_uid != os.getuid() or d.stat().st_mode & 0o077:
        parser.error("Need private, owned run directory")
    with (d / "events.jsonl").open("a+") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        f.seek(0)
        events = [json.loads(line) for line in f]
        now = int(time.time())
        if a.action in STEPS:
            gate = GATES[a.action]
            if a.action == "SEALED" and (
                not events or a.deadline != deadlines(events[0])[0]
            ):
                parser.error("Guest cutoff does not match ledger")
            advance(events, a.action, now)
            row: dict[str, object] = dict(stage=a.action, at=now, evidence=gate)
            if a.action == "T0":
                row["approved_end"] = a.approved_end
            if a.action == "SEALED":
                row["deadline"] = a.deadline
            f.write(json.dumps(row) + "\n")
            f.flush()
            os.fsync(f.fileno())
            events.append(row)
        if not events:
            parser.error("No run")
        info = report(events, now)
        if a.action == "cost":
            if a.cpu_seconds is None or a.volume_seconds is None:
                parser.error("Supply actual instance and volume seconds")
            info.update(costs(a.cpu_seconds, a.volume_seconds, a.bill))
        if a.action == "T0":
            (d / "deadline").write_text(str(info["close_by_utc_epoch"]))
        print(json.dumps(info))


if __name__ == "__main__":
    main()
