#!/usr/bin/env python3
"""Submit portfonia.com URLs to IndexNow (issue #909).

Usage (from the repository root):
    python3 scripts/indexnow_submit.py URL [URL ...]
    python3 scripts/indexnow_submit.py --all          # every <loc> in the live sitemap
    python3 scripts/indexnow_submit.py --all --dry-run

The key is the single 32-hex-character .txt file in frontend/public/, which the
site serves at https://portfonia.com/<key>.txt. One POST goes to the shared
IndexNow endpoint; participating engines (Bing and others) share it.
Exit codes: 0 accepted (HTTP 200/202), 1 rejected or unreachable, 2 bad input.
Standard library only.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path

SITE = "https://portfonia.com"
HOST = "portfonia.com"
ENDPOINT = "https://api.indexnow.org/indexnow"
SITEMAP = f"{SITE}/sitemap.xml"
PUBLIC_DIR = Path(__file__).resolve().parent.parent / "frontend" / "public"
KEY_FILE = re.compile(r"^[0-9a-f]{32}\.txt$")
SM_NS = "{http://www.sitemaps.org/schemas/sitemap/0.9}"
USER_AGENT = "PortfoniaIndexNow/1.0 (+https://portfonia.com)"


def read_key(public_dir: Path = PUBLIC_DIR) -> str:
    files = [p for p in public_dir.iterdir() if KEY_FILE.match(p.name)]
    if len(files) != 1:
        raise SystemExit(f"[ERR] expected exactly one IndexNow key file in {public_dir}, found {len(files)}")
    key = files[0].read_text(encoding="utf-8").strip()
    if key != files[0].stem:
        raise SystemExit(f"[ERR] {files[0].name} content does not match its name")
    return key


def sitemap_urls() -> list[str]:
    request = urllib.request.Request(SITEMAP, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(request, timeout=30) as response:
        root = ET.fromstring(response.read())
    return [node.text.strip() for node in root.iter(f"{SM_NS}loc") if node.text]


def on_site(url: str) -> bool:
    return url == SITE or url.startswith(SITE + "/")


def build_payload(key: str, urls: list[str]) -> dict[str, object]:
    return {"host": HOST, "key": key, "keyLocation": f"{SITE}/{key}.txt", "urlList": urls}


def submit(payload: dict[str, object]) -> int:
    request = urllib.request.Request(
        ENDPOINT,
        data=json.dumps(payload).encode("utf-8"),
        method="POST",
        headers={"Content-Type": "application/json; charset=utf-8", "User-Agent": USER_AGENT},
    )
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            return int(response.status)
    except urllib.error.HTTPError as exc:
        return int(exc.code)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("urls", nargs="*", help="URLs on https://portfonia.com to submit")
    parser.add_argument("--all", action="store_true", help="submit every URL in the live sitemap")
    parser.add_argument("--dry-run", action="store_true", help="print the payload and send nothing")
    args = parser.parse_args(argv)

    if args.all == bool(args.urls):
        print("[ERR] give URLs or --all, not both or neither", file=sys.stderr)
        return 2
    urls = sitemap_urls() if args.all else list(dict.fromkeys(args.urls))
    outside = [u for u in urls if not on_site(u)]
    if outside or not urls:
        print(f"[ERR] not on {SITE}: {outside}" if outside else "[ERR] no URLs", file=sys.stderr)
        return 2
    payload = build_payload(read_key(), urls)
    if args.dry_run:
        print(json.dumps(payload, indent=2))
        print(f"[i] dry run: {len(urls)} URLs, nothing sent")
        return 0
    status = submit(payload)
    accepted = status in (200, 202)
    print(f"[{'OK' if accepted else 'ERR'}] IndexNow HTTP {status} for {len(urls)} URLs")
    return 0 if accepted else 1


if __name__ == "__main__":
    sys.exit(main())
