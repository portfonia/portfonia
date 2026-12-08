from __future__ import annotations

import sys
from collections.abc import Callable, Mapping
from pathlib import Path

import httpx
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

SITE = "https://example.test"

SITEMAP = f"""<?xml version="1.0" encoding="UTF-8"?>
<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9"
        xmlns:xhtml="http://www.w3.org/1999/xhtml">
  <url><loc>{SITE}/</loc>
    <xhtml:link rel="alternate" hreflang="en" href="{SITE}/"/>
    <xhtml:link rel="alternate" hreflang="es" href="{SITE}/es"/>
  </url>
  <url><loc>{SITE}/es</loc>
    <xhtml:link rel="alternate" hreflang="en" href="{SITE}/"/>
    <xhtml:link rel="alternate" hreflang="es" href="{SITE}/es"/>
  </url>
</urlset>"""


def page(
    url: str,
    lang: str,
    *,
    title: str = "Title",
    description: str = "Description",
    canonical: str | None = None,
    robots: str | None = None,
    jsonld: str = '{"@type": "WebSite"}',
) -> str:
    canonical_tag = f'<link rel="canonical" href="{canonical or url}">'
    robots_tag = f'<meta name="robots" content="{robots}">' if robots else ""
    return (
        f'<!doctype html><html lang="{lang}"><head><title>{title}</title>'
        f'<meta name="description" content="{description}">{robots_tag}{canonical_tag}'
        f'<link rel="alternate" hreflang="en" href="{SITE}">'
        f'<link rel="alternate" hreflang="es" href="{SITE}/es">'
        f'<script type="application/ld+json">{jsonld}</script></head><body></body></html>'
    )


Routes = dict[str, httpx.Response | Callable[[httpx.Request], httpx.Response]]


def healthy_routes() -> Routes:
    html = {"content-type": "text/html; charset=utf-8"}
    return {
        f"{SITE}/robots.txt": httpx.Response(
            200,
            text=f"User-Agent: *\nAllow: /\nDisallow: /private\n\nSitemap: {SITE}/sitemap.xml\n",
        ),
        f"{SITE}/sitemap.xml": httpx.Response(200, text=SITEMAP),
        f"{SITE}/": httpx.Response(200, text=page(f"{SITE}", "en", title="Home"), headers=html),
        f"{SITE}/es": httpx.Response(
            200,
            text=page(f"{SITE}/es", "es", title="Inicio", description="Descripcion"),
            headers=html,
        ),
        f"{SITE}/pricing": httpx.Response(200, text="pricing", headers=html),
        "http://example.test/": httpx.Response(308, headers={"location": f"{SITE}/"}),
        "https://www.example.test/": httpx.Response(301, headers={"location": f"{SITE}/"}),
        "http://www.example.test/": httpx.Response(
            308, headers={"location": "https://www.example.test/"}
        ),
        f"{SITE}/llms.txt": httpx.Response(200, text="# llms"),
        f"{SITE}/agent.md": httpx.Response(200, text="# agent"),
    }


def make_client(
    routes: Mapping[str, httpx.Response | Callable[[httpx.Request], httpx.Response]],
) -> httpx.Client:
    def handler(request: httpx.Request) -> httpx.Response:
        key = str(request.url)
        target = routes.get(key)
        if target is None:
            return httpx.Response(404, text="missing")
        return target(request) if callable(target) else target

    return httpx.Client(transport=httpx.MockTransport(handler), follow_redirects=False)


@pytest.fixture
def no_sleep() -> Callable[[float], None]:
    return lambda _seconds: None
