"""Run on the P1 guest. Write a bounded, secret-free resource trace to stdout."""

from pathlib import Path
import json
import shutil
import time


def counters() -> list[int]:
    return [int(v) for v in Path("/proc/stat").read_text().splitlines()[0].split()[1:9]]


def sample() -> None:
    until = int(Path("deadline").read_text())
    nic = next(
        line.split()[0]
        for line in Path("/proc/net/route").read_text().splitlines()
        if line.split()[1] == "00000000"
    )
    stats = Path("/sys/class/net") / nic / "statistics"
    previous = counters()
    while time.time() < until and not Path("CLOSED").exists():
        time.sleep(5)
        current = counters()
        total = max(1, sum(current) - sum(previous))
        mem = {
            s.split(":")[0]: int(s.split()[1])
            for s in Path("/proc/meminfo").read_text().splitlines()
        }
        print(
            json.dumps(
                dict(
                    utc=int(time.time()),
                    cpu_busy_pct=round(
                        100
                        * (
                            1
                            - (current[3] - previous[3] + current[4] - previous[4])
                            / total
                        ),
                        1,
                    ),
                    available_kib=mem["MemAvailable"],
                    swap_used_kib=mem["SwapTotal"] - mem["SwapFree"],
                    disk_free=shutil.disk_usage("/").free,
                    rx=int((stats / "rx_bytes").read_text()),
                    tx=int((stats / "tx_bytes").read_text()),
                )
            ),
            flush=True,
        )
        previous = current


if __name__ == "__main__":
    sample()
