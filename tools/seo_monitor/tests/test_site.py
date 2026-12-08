from __future__ import annotations

from collections.abc import Callable
from typing import Any

import httpx
from conftest import SITE, healthy_routes, make_client, page

from seo_monitor.model import SourceResult
from seo_monitor.net import trace
from seo_monitor.parse import parse_html, parse_sitemap
from seo_monitor.site import collect_site

Sleep = Callable[[float], None]
HTML = {"content-type": "text/html"}


def site_of(*args: Any, **kwargs: Any) -> SourceResult:
    return collect_site(*args, **kwargs)[0]


def rules(result: object) -> set[tuple[str, str]]:
    return {f.key for f in result.findings}  # type: ignore[attr-defined]


def test_healthy_site_has_no_findings(no_sleep: Sleep) -> None:
    result = site_of(make_client(healthy_routes()), SITE, sleep=no_sleep)
    assert result.status == "ok"
    assert rules(result) == set()
    assert result.data["sitemap_url_count"] == 2
    # Root "/" vs "" equivalence: sitemap uses SITE/, the page uses SITE.
    assert ("url-hreflang-mismatch", f"{SITE}/") in result.evaluated
    assert ("url-canonical-not-self", f"{SITE}/") in result.evaluated


def test_sitemap_index_recursion() -> None:
    index = """<sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
      <sitemap><loc>https://example.test/a.xml</loc></sitemap></sitemapindex>"""
    doc = parse_sitemap(index)
    assert doc.children == ["https://example.test/a.xml"] and doc.urls == {}


def test_sitemap_index_is_followed(no_sleep: Sleep) -> None:
    routes = healthy_routes()
    routes[f"{SITE}/sitemap.xml"] = httpx.Response(
        200,
        text='<sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
        f"<sitemap><loc>{SITE}/sm-1.xml</loc></sitemap></sitemapindex>",
    )
    routes[f"{SITE}/sm-1.xml"] = healthy_routes()[f"{SITE}/sitemap.xml"]
    result = site_of(make_client(routes), SITE, sleep=no_sleep)
    assert result.data["sitemaps"] == [f"{SITE}/sitemap.xml", f"{SITE}/sm-1.xml"]
    assert result.data["sitemap_url_count"] == 2


def test_unavailable_sitemap_fails_source(no_sleep: Sleep) -> None:
    routes = healthy_routes()
    routes[f"{SITE}/sitemap.xml"] = httpx.Response(503)
    result = site_of(make_client(routes), SITE, sleep=no_sleep)
    assert result.status == "failed"
    assert rules(result) == {("sitemap-unavailable", "site")}


def test_invalid_sitemap_xml_fails_source(no_sleep: Sleep) -> None:
    routes = healthy_routes()
    routes[f"{SITE}/sitemap.xml"] = httpx.Response(200, text="<urlset><url>")
    assert site_of(make_client(routes), SITE, sleep=no_sleep).status == "failed"


def test_each_url_rule_fires(no_sleep: Sleep) -> None:
    routes = healthy_routes()
    routes[f"{SITE}/robots.txt"] = httpx.Response(
        200, text=f"User-Agent: *\nDisallow: /es\nSitemap: {SITE}/sitemap.xml\n"
    )
    routes[f"{SITE}/es"] = httpx.Response(
        200,
        text=page(
            f"{SITE}/es",
            "en",
            title="",
            description="",
            canonical=f"{SITE}/",
            robots="noindex, follow",
            jsonld="{broken",
        ).replace(f'hreflang="es" href="{SITE}/es"', f'hreflang="es" href="{SITE}/other"'),
        headers=HTML,
    )
    found = rules(site_of(make_client(routes), SITE, sleep=no_sleep))
    es = f"{SITE}/es"
    for rule in (
        "url-robots-blocked",
        "url-noindex",
        "url-canonical-not-self",
        "url-hreflang-mismatch",
        "url-lang-mismatch",
        "url-title-missing",
        "url-description-missing",
        "url-jsonld-invalid",
    ):
        assert (rule, es) in found, rule
    assert ("url-noindex", f"{SITE}/") not in found


def test_x_robots_tag_noindex(no_sleep: Sleep) -> None:
    routes = healthy_routes()
    routes[f"{SITE}/es"] = httpx.Response(
        200,
        text=page(f"{SITE}/es", "es", title="Inicio", description="D"),
        headers={**HTML, "x-robots-tag": "googlebot: noindex"},
    )
    assert ("url-noindex", f"{SITE}/es") in rules(
        site_of(make_client(routes), SITE, sleep=no_sleep)
    )


def test_redirecting_sitemap_url_is_not_200(no_sleep: Sleep) -> None:
    routes = healthy_routes()
    routes[f"{SITE}/es"] = httpx.Response(301, headers={"location": f"{SITE}/"})
    result = site_of(make_client(routes), SITE, sleep=no_sleep)
    finding = next(f for f in result.findings if f.key == ("url-status-not-200", f"{SITE}/es"))
    assert finding.detail["status"] == 301
    assert finding.detail["final_url"] == f"{SITE}/"
    # Rules that need the HTML were not evaluated for that URL.
    assert ("url-title-missing", f"{SITE}/es") not in result.evaluated


def test_duplicate_titles_within_locale_only(no_sleep: Sleep) -> None:
    routes = healthy_routes()
    routes[f"{SITE}/es"] = httpx.Response(
        200, text=page(f"{SITE}/es", "es", title="Home"), headers=HTML
    )
    found = rules(site_of(make_client(routes), SITE, sleep=no_sleep))
    # Same title, different locales: not a duplicate.
    assert not any(r == "duplicate-title" for r, _ in found)


def test_host_redirect_and_bot_and_agent_doc_rules(no_sleep: Sleep) -> None:
    routes = healthy_routes()
    routes["https://www.example.test/"] = httpx.Response(200, text="no redirect")
    routes[f"{SITE}/llms.txt"] = httpx.Response(200, text="  ")

    def block_gptbot(request: httpx.Request) -> httpx.Response:
        if "GPTBot" in request.headers.get("user-agent", ""):
            return httpx.Response(403)
        return httpx.Response(200, text="pricing")

    routes[f"{SITE}/pricing"] = block_gptbot
    found = rules(site_of(make_client(routes), SITE, sleep=no_sleep))
    assert ("host-redirect", "https://www.example.test/") in found
    assert ("host-redirect", "http://example.test/") not in found
    assert ("bot-blocked", f"{SITE}/pricing [GPTBot]") in found
    assert ("bot-blocked", f"{SITE}/pricing [ClaudeBot]") not in found
    assert ("agent-doc-unavailable", f"{SITE}/llms.txt") in found


def test_redirect_chain_and_loop(no_sleep: Sleep) -> None:
    routes = {
        "https://a.test/1": httpx.Response(301, headers={"location": "/2"}),
        "https://a.test/2": httpx.Response(302, headers={"location": "https://a.test/3"}),
        "https://a.test/3": httpx.Response(200, text="ok"),
        "https://a.test/x": httpx.Response(301, headers={"location": "/y"}),
        "https://a.test/y": httpx.Response(301, headers={"location": "/x"}),
    }
    client = make_client(routes)
    chain = trace(client, "https://a.test/1", sleep=no_sleep)
    assert [h.status for h in chain.hops] == [301, 302, 200]
    assert chain.final_url == "https://a.test/3"
    loop = trace(client, "https://a.test/x", sleep=no_sleep)
    assert loop.error == "redirect_loop"
    assert len(loop.hops) == 2


def test_redirect_chain_limit(no_sleep: Sleep) -> None:
    routes: dict[str, httpx.Response] = {
        f"https://a.test/{i}": httpx.Response(301, headers={"location": f"/{i + 1}"})
        for i in range(10)
    }
    traced = trace(make_client(routes), "https://a.test/0", sleep=no_sleep)
    assert traced.error == "too_many_redirects"
    assert len(traced.hops) == 6


def test_retry_on_503_then_success(no_sleep: Sleep) -> None:
    calls = {"n": 0}

    def flaky(_request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        return httpx.Response(503) if calls["n"] < 3 else httpx.Response(200, text="ok")

    traced = trace(make_client({"https://a.test/": flaky}), "https://a.test/", sleep=no_sleep)
    assert traced.first_status == 200 and calls["n"] == 3


def test_multiple_canonicals_are_flagged() -> None:
    meta = parse_html(
        '<html lang="en"><head><link rel="canonical" href="https://a"><link rel="canonical" '
        'href="https://b"></head></html>'
    )
    assert meta.canonicals == ["https://a", "https://b"]
