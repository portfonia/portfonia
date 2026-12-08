"""Site source behaviour when robots.txt, a sitemap or a page is unavailable."""

from __future__ import annotations

from collections.abc import Callable

import httpx
from conftest import SITE, SITEMAP, healthy_routes, make_client

from seo_monitor.model import SourceResult
from seo_monitor.site import collect_site

Sleep = Callable[[float], None]


def site_of(client: httpx.Client, sleep: Sleep) -> SourceResult:
    return collect_site(client, SITE, sleep=sleep)[0]


def rules(result: SourceResult) -> set[tuple[str, str]]:
    return {f.key for f in result.findings}


def test_robots_blocked_with_allow_first_order(no_sleep: Sleep) -> None:
    routes = healthy_routes()
    routes[f"{SITE}/robots.txt"] = httpx.Response(
        200, text=f"User-Agent: *\nAllow: /\nDisallow: /es\nSitemap: {SITE}/sitemap.xml\n"
    )
    assert ("url-robots-blocked", f"{SITE}/es") in rules(site_of(make_client(routes), no_sleep))


def test_robots_5xx_fails_robots_source_only(no_sleep: Sleep) -> None:
    routes = healthy_routes()
    routes[f"{SITE}/robots.txt"] = httpx.Response(503)
    site, robots = collect_site(make_client(routes), SITE, sleep=no_sleep)
    assert robots.status == "failed" and "503" in (robots.error or "")
    assert site.status == "ok" and site.data["sitemap_url_count"] == 2  # sitemap.xml fallback
    assert not any(rule == "url-robots-blocked" for rule, _ in site.evaluated)


def test_robots_connection_error_still_reads_sitemap(no_sleep: Sleep) -> None:
    routes = healthy_routes()

    def down(_request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused")

    routes[f"{SITE}/robots.txt"] = down
    site, robots = collect_site(make_client(routes), SITE, sleep=no_sleep)
    assert robots.status == "failed" and site.status == "ok"


def test_robots_4xx_means_no_restrictions(no_sleep: Sleep) -> None:
    routes = healthy_routes()
    routes[f"{SITE}/robots.txt"] = httpx.Response(404)
    site, robots = collect_site(make_client(routes), SITE, sleep=no_sleep)
    assert robots.status == "ok"
    assert ("url-robots-blocked", f"{SITE}/es") in site.evaluated
    assert rules(site) == set()


def test_duplicates_not_evaluated_when_locale_incomplete(no_sleep: Sleep) -> None:
    routes = healthy_routes()
    routes[f"{SITE}/es"] = httpx.Response(503)
    result = site_of(make_client(routes), no_sleep)
    # /es failed, so no "es" page may prove a duplicate is gone; "en" is complete.
    assert ("duplicate-title", f"{SITE}/") in result.evaluated
    assert not any(
        scope == f"{SITE}/es" for rule, scope in result.evaluated if rule.startswith("duplicate-")
    )


def test_duplicate_in_incomplete_locale_is_unverified_not_resolved(no_sleep: Sleep) -> None:
    html = {"content-type": "text/html"}
    routes = healthy_routes()
    sitemap = SITEMAP.replace(
        "</urlset>",
        f"<url><loc>{SITE}/es/a</loc></url><url><loc>{SITE}/es/b</loc></url></urlset>",
    )
    routes[f"{SITE}/sitemap.xml"] = httpx.Response(200, text=sitemap)
    routes[f"{SITE}/es/a"] = httpx.Response(
        200, text='<html lang="es"><head><title>Inicio</title></head></html>', headers=html
    )
    routes[f"{SITE}/es/b"] = httpx.Response(503)
    result = site_of(make_client(routes), no_sleep)
    # "Inicio" on /es and /es/a is still observed and reported.
    assert ("duplicate-title", f"{SITE}/es/a") in rules(result)
    # But no "es" check counts as evaluated while /es/b is missing.
    assert ("duplicate-title", f"{SITE}/es/a") in result.evaluated  # via the finding itself
    assert ("duplicate-description", f"{SITE}/es") not in result.evaluated


def test_invalid_sitemap_is_retried_three_times(no_sleep: Sleep) -> None:
    calls = {"n": 0}

    def broken(_request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        return httpx.Response(200, text="<urlset><url>")

    routes = healthy_routes()
    routes[f"{SITE}/sitemap.xml"] = broken
    assert site_of(make_client(routes), no_sleep).status == "failed"
    assert calls["n"] == 3


def test_sitemap_recovers_on_second_attempt(no_sleep: Sleep) -> None:
    calls = {"n": 0}

    def flaky(_request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        return (
            httpx.Response(200, text="<broken")
            if calls["n"] == 1
            else httpx.Response(200, text=SITEMAP)
        )

    routes = healthy_routes()
    routes[f"{SITE}/sitemap.xml"] = flaky
    assert site_of(make_client(routes), no_sleep).status == "ok"


def test_robots_429_is_unavailable_not_unrestricted(no_sleep: Sleep) -> None:
    routes = healthy_routes()
    routes[f"{SITE}/robots.txt"] = httpx.Response(429)
    site, robots = collect_site(make_client(routes), SITE, sleep=no_sleep)
    assert robots.status == "failed" and "429" in (robots.error or "")
    assert not any(rule == "url-robots-blocked" for rule, _ in site.evaluated)


def test_persistent_sitemap_503_makes_exactly_three_requests() -> None:
    calls = {"n": 0}
    sleeps: list[float] = []

    def down(_request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        return httpx.Response(503)

    routes = healthy_routes()
    routes[f"{SITE}/sitemap.xml"] = down
    assert collect_site(make_client(routes), SITE, sleep=sleeps.append)[0].status == "failed"
    assert calls["n"] == 3
    assert len(sleeps) == 2  # backoff between the three attempts only


def test_sitemap_retry_honors_retry_after() -> None:
    calls = {"n": 0}
    sleeps: list[float] = []

    def maintenance(_request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        if calls["n"] < 3:
            return httpx.Response(503, headers={"retry-after": "30"})
        return httpx.Response(200, text=SITEMAP)

    routes = healthy_routes()
    routes[f"{SITE}/sitemap.xml"] = maintenance
    site, _ = collect_site(make_client(routes), SITE, sleep=sleeps.append)
    assert site.status == "ok"
    assert sleeps[:2] == [30.0, 30.0]
