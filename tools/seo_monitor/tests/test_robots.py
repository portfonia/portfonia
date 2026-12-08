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


def test_equivalent_googlebot_group_names() -> None:
    for name in ("Googlebot/1.2", "Googlebot*", "googlebot"):
        rules = parse_robots(f"User-agent: *\nAllow: /\n\nUser-agent: {name}\nDisallow: /private\n")
        assert not rules.allowed("Googlebot", "https://x.test/private"), name
    # A shorter, different token must not capture Googlebot.
    rules = parse_robots("User-agent: google\nDisallow: /\n")
    assert rules.allowed("Googlebot", "https://x.test/a")


def test_percent_encoding_is_normalized() -> None:
    rules = parse_robots("User-agent: *\nDisallow: /\u30c4\nDisallow: /private\nDisallow: /a%2Fb\n")
    assert not rules.allowed("Googlebot", "https://x.test/%E3%83%84")
    assert not rules.allowed("Googlebot", "https://x.test/%e3%83%84")
    assert not rules.allowed("Googlebot", "https://x.test/%70rivate")
    # An encoded reserved "/" stays distinct from a literal one.
    assert rules.allowed("Googlebot", "https://x.test/a/b")
    assert not rules.allowed("Googlebot", "https://x.test/a%2fb")


def test_ignored_directive_does_not_split_a_group() -> None:
    rules = parse_robots(
        "User-agent: Googlebot\nCrawl-delay: 5\nUser-agent: otherbot\nDisallow: /\n"
    )
    assert not rules.allowed("Googlebot", "https://x.test/anything")
    assert not rules.allowed("otherbot", "https://x.test/anything")
