"""Tailscale path checks for P1. Reads `tailscale` JSON, never the network."""

import json
import subprocess
import sys
from typing import Any


def relay_gap(derp: dict[str, Any], regions: set[str], blocked: set[str]) -> str | None:
    """First blocked region whose relays are not all pinned in blocked."""
    for region in sorted(regions):
        nodes = derp.get(region, {}).get("Nodes", [])
        # A node without an explicit IPv4 is resolved by DNS and cannot be pinned.
        if not nodes or any(n.get("IPv4") not in blocked for n in nodes):
            return region
    return None


def path_verdict(peer: dict[str, Any], derp: dict[str, Any], regions: set[str]) -> str:
    """Describe the phone path; raise on anything but direct or an allowed relay."""
    if not peer.get("Active"):
        raise ValueError("phone peer not active; load a page and retry")
    if peer.get("PeerRelay"):
        raise ValueError("phone traffic uses a peer relay")
    if peer.get("CurAddr"):
        return "direct"
    codes = {v.get("RegionCode"): k for k, v in derp.items()}
    region = codes.get(peer.get("Relay") or "")
    if region is None or region in regions:
        raise ValueError("phone traffic uses an unknown or blocked relay")
    return "relay region " + region


def _lines(name: str) -> set[str]:
    with open(name) as f:
        return {line.strip() for line in f if line.strip()}


def _json(*args: str) -> Any:
    return json.loads(subprocess.check_output(["tailscale", *args]))


if __name__ == "__main__":
    derp = _json("debug", "derp-map")["Regions"]
    regions = _lines("blocked-derp")
    if sys.argv[1:] == ["relays"]:
        gap = relay_gap(derp, regions, _lines("blocked-relay"))
        if gap:
            sys.exit("relay region not fully blocked: " + gap)
    elif sys.argv[1:] == ["path"]:
        phone = open("phone.ip").read().strip()
        peers = [
            p
            for p in _json("status", "--json")["Peer"].values()
            if phone in p.get("TailscaleIPs", [])
        ]
        if len(peers) != 1:
            sys.exit("phone peer not found")
        try:
            print("phone path:", path_verdict(peers[0], derp, regions))
        except ValueError as exc:
            sys.exit(str(exc))
    else:
        sys.exit("usage: tsnet.py relays | path")
