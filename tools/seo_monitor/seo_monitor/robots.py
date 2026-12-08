"""robots.txt parsing with Google's order of precedence.

Google picks the group whose user-agent product token equals the crawler's
(``Googlebot/1.2`` and ``Googlebot*`` both name ``googlebot``), falling back
to ``*``; then the matching rule with the longest path wins, and on a tie the
least restrictive (``Allow``) rule wins. ``*`` matches any sequence and a
trailing ``$`` anchors the end. Rules and URLs are compared after the same
percent-encoding normalization. Directives other than user-agent, allow and
disallow do not end a group. ``urllib.robotparser`` uses first-match order
instead, which misreads files that start with ``Allow: /``.
https://developers.google.com/crawling/docs/robots-txt/robots-txt-spec
"""

from __future__ import annotations

import re
import string
from dataclasses import dataclass, field
from urllib.parse import quote, urlsplit

_UNRESERVED = set(string.ascii_letters + string.digits + "-._~")
_ESCAPE = re.compile(r"%([0-9A-Fa-f]{2})")


def _agent_token(value: str) -> str:
    value = value.strip().lower()
    if value == "*":
        return "*"
    return value.split("/", 1)[0].rstrip("*").strip()


def _canon(text: str) -> str:
    """Percent-encode non-ASCII as UTF-8, decode escaped unreserved characters,
    and upper-case every remaining escape (reserved escapes stay encoded)."""
    encoded = "".join(ch if ord(ch) < 128 else quote(ch, safe="") for ch in text)

    def fix(match: re.Match[str]) -> str:
        char = chr(int(match.group(1), 16))
        return char if char in _UNRESERVED else "%" + match.group(1).upper()

    return _ESCAPE.sub(fix, encoded)


@dataclass
class RobotsRules:
    groups: dict[str, list[tuple[bool, str]]] = field(default_factory=dict)  # token -> rules
    sitemaps: list[str] = field(default_factory=list)

    def _rules_for(self, agent: str) -> list[tuple[bool, str]]:
        token = _agent_token(agent)
        if token in self.groups:
            return self.groups[token]
        return self.groups.get("*", [])

    def allowed(self, agent: str, url: str) -> bool:
        parts = urlsplit(url)
        path = _canon((parts.path or "/") + (f"?{parts.query}" if parts.query else ""))
        winner: tuple[int, bool] | None = None
        for allow, raw_pattern in self._rules_for(agent):
            pattern = _canon(raw_pattern)
            if not pattern or not _matches(pattern, path):
                continue
            candidate = (len(pattern), allow)
            if winner is None or candidate > winner:  # longer wins; tie -> allow (True > False)
                winner = candidate
        return True if winner is None else winner[1]


def _matches(pattern: str, path: str) -> bool:
    anchored = pattern.endswith("$")
    body = pattern[:-1] if anchored else pattern
    regex = "".join(".*" if ch == "*" else re.escape(ch) for ch in body)
    return re.match(regex + ("$" if anchored else ""), path) is not None


def parse_robots(text: str) -> RobotsRules:
    rules = RobotsRules()
    current: list[str] = []
    last_was_agent = False
    for raw in text.splitlines():
        line = raw.split("#", 1)[0].strip()
        if ":" not in line:
            continue
        key, value = (part.strip() for part in line.split(":", 1))
        key = key.lower()
        if key == "user-agent":
            if not last_was_agent:
                current = []
            token = _agent_token(value)
            current.append(token)
            rules.groups.setdefault(token, [])
            last_was_agent = True
        elif key in {"allow", "disallow"}:
            for token in current:
                rules.groups[token].append((key == "allow", value))
            last_was_agent = False
        elif key == "sitemap":
            rules.sitemaps.append(value)
        # Other directives (crawl-delay, ...) are ignored and do not end a group.
    return rules
