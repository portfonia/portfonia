from __future__ import annotations

from seo_monitor.robots import parse_robots

# The production robots.txt shape: a blanket Allow first, specific Disallows after.
PRODUCTION_SHAPE = """User-Agent: *
Allow: /
Disallow: /holdings
Disallow: /jade/what-if
Disallow: /api/

Sitemap: https://portfonia.com/sitemap.xml
"""


def test_longest_match_wins_regardless_of_order() -> None:
    rules = parse_robots(PRODUCTION_SHAPE)
    assert not rules.allowed("Googlebot", "https://portfonia.com/holdings")
    assert not rules.allowed("Googlebot", "https://portfonia.com/jade/what-if?x=1")
    assert rules.allowed("Googlebot", "https://portfonia.com/jade")
    assert rules.allowed("Googlebot", "https://portfonia.com/pricing")
    assert rules.allowed("Googlebot", "https://portfonia.com")
    assert rules.sitemaps == ["https://portfonia.com/sitemap.xml"]


def test_tie_goes_to_allow_and_specific_agent_group_wins() -> None:
    rules = parse_robots(
        "User-agent: *\nDisallow: /a\n\nUser-agent: Googlebot\nDisallow: /b\nAllow: /b\n"
    )
    assert rules.allowed("Googlebot", "https://x.test/a")  # its own group has no /a rule
    assert rules.allowed("Googlebot", "https://x.test/b")  # tie: Allow wins
    assert not rules.allowed("bingbot", "https://x.test/a")


def test_wildcards_and_end_anchor() -> None:
    rules = parse_robots("User-agent: *\nDisallow: /*.pdf$\nDisallow: /private*/x\n")
    assert not rules.allowed("Googlebot", "https://x.test/files/a.pdf")
    assert rules.allowed("Googlebot", "https://x.test/files/a.pdf?download=1")
    assert not rules.allowed("Googlebot", "https://x.test/private-area/x")


def test_grouped_user_agents_share_rules_and_empty_disallow_allows() -> None:
    rules = parse_robots("User-agent: a\nUser-agent: b\nDisallow: /z\n\nUser-agent: *\nDisallow:\n")
    assert not rules.allowed("a", "https://x.test/z")
    assert not rules.allowed("b", "https://x.test/z")
    assert rules.allowed("c", "https://x.test/z")
