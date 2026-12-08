"""robots.txt parsing with Google's order of precedence.

Google picks the group for the most specific matching user agent (falling back
to ``*``), then applies the matching rule with the longest path; on a tie the
least restrictive (``Allow``) rule wins. ``*`` matches any sequence and a
trailing ``$`` anchors the end. ``urllib.robotparser`` uses first-match order
instead, which misreads files that start with ``Allow: /``.
https://developers.google.com/crawling/docs/robots-txt/robots-txt-spec
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from urllib.parse import urlsplit


@dataclass
class RobotsRules:
    groups: dict[str, list[tuple[bool, str]]] = field(default_factory=dict)  # agent -> rules
    sitemaps: list[str] = field(default_factory=list)

    def _rules_for(self, agent: str) -> list[tuple[bool, str]]:
        token = agent.lower()
        best = [a for a in self.groups if a != "*" and token.startswith(a)]
        if best:
            return self.groups[max(best, key=len)]
        return self.groups.get("*", [])

    def allowed(self, agent: str, url: str) -> bool:
        parts = urlsplit(url)
        path = (parts.path or "/") + (f"?{parts.query}" if parts.query else "")
        winner: tuple[int, bool] | None = None
        for allow, pattern in self._rules_for(agent):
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
            agent = value.lower()
            current.append(agent)
            rules.groups.setdefault(agent, [])
            last_was_agent = True
        elif key in {"allow", "disallow"}:
            for agent in current:
                rules.groups[agent].append((key == "allow", value))
            last_was_agent = False
        elif key == "sitemap":
            rules.sitemaps.append(value)
        else:
            last_was_agent = False
    return rules
