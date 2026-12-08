"""Live-site checks: robots.txt, sitemap, every sitemap URL, hosts, bots, agent docs."""

from __future__ import annotations

import time
from collections import defaultdict
from typing import Any
from urllib.parse import urlsplit

import httpx

from seo_monitor.access_log import MONITOR_MARKER
from seo_monitor.model import SITE_SCOPE, SourceResult, failed
from seo_monitor.net import Sleep, Traced, request_with_retry, retry_after, trace
from seo_monitor.parse import SitemapError, parse_html, parse_sitemap, robots_noindex
from seo_monitor.robots import RobotsRules, parse_robots

LOCALE_PREFIXES = ("es", "zh-Hans", "zh-Hant")
MAX_SITEMAP_DEPTH = 3
SITEMAP_ATTEMPTS = 3


class _SitemapHttpError(SitemapError):
    def __init__(self, message: str, retry_after_seconds: float | None) -> None:
        super().__init__(message)
        self.retry_after_seconds = retry_after_seconds


BOT_USER_AGENTS = {
    "Googlebot": "Mozilla/5.0 (compatible; Googlebot/2.1; +http://www.google.com/bot.html)",
    "bingbot": "Mozilla/5.0 (compatible; bingbot/2.0; +http://www.bing.com/bingbot.htm)",
    "GPTBot": "Mozilla/5.0 AppleWebKit/537.36 (KHTML, like Gecko; compatible; GPTBot/1.2; "
    "+https://openai.com/gptbot)",
    "OAI-SearchBot": "Mozilla/5.0 AppleWebKit/537.36 (KHTML, like Gecko; compatible; "
    "OAI-SearchBot/1.0; +https://openai.com/searchbot)",
    "ClaudeBot": "Mozilla/5.0 AppleWebKit/537.36 (KHTML, like Gecko; compatible; ClaudeBot/1.0; "
    "+claudebot@anthropic.com)",
    "PerplexityBot": "Mozilla/5.0 AppleWebKit/537.36 (KHTML, like Gecko; compatible; "
    "PerplexityBot/1.0; +https://perplexity.ai/perplexitybot)",
}
BOT_PATHS = ("/", "/pricing")
AGENT_DOCS = ("/llms.txt", "/agent.md")


def expected_locale(url: str) -> str:
    first = urlsplit(url).path.strip("/").split("/", 1)[0]
    return first if first in LOCALE_PREFIXES else "en"


def _norm(url: str) -> str:
    """Treat an empty path and "/" as the same URL (RFC 3986); nothing else."""
    parts = urlsplit(url)
    return parts._replace(path=parts.path or "/").geturl()


def _norm_map(alternates: dict[str, str]) -> dict[str, str]:
    return {lang: _norm(href) for lang, href in alternates.items()}


def _fetch_sitemaps(
    client: httpx.Client, root_url: str, sleep: Sleep
) -> tuple[dict[str, dict[str, str]], list[str]]:
    urls: dict[str, dict[str, str]] = {}
    fetched: list[str] = []
    queue = [(root_url, 0)]
    while queue:
        url, depth = queue.pop(0)
        if url in fetched:
            continue
        # One request per attempt: the caller owns the 3-attempt budget.
        response = client.get(url)
        if response.status_code != 200:
            raise _SitemapHttpError(
                f"{url} returned HTTP {response.status_code}", retry_after(response)
            )
        fetched.append(url)
        doc = parse_sitemap(response.text)
        for loc, alternates in doc.urls.items():
            urls.setdefault(loc, alternates)
        if doc.children and depth >= MAX_SITEMAP_DEPTH:
            raise SitemapError(f"sitemap index nesting deeper than {MAX_SITEMAP_DEPTH}")
        queue.extend((child, depth + 1) for child in doc.children)
    if not urls:
        raise SitemapError("sitemap lists no URLs")
    return urls, fetched


def _fetch_sitemaps_with_attempts(
    client: httpx.Client, root_url: str, sleep: Sleep
) -> tuple[dict[str, dict[str, str]], list[str]]:
    """Fetch and parse, retrying the whole sitemap read up to SITEMAP_ATTEMPTS times."""
    for attempt in range(SITEMAP_ATTEMPTS):
        try:
            return _fetch_sitemaps(client, root_url, sleep)
        except (httpx.HTTPError, SitemapError) as exc:
            if attempt == SITEMAP_ATTEMPTS - 1:
                raise
            # Honor a bounded Retry-After from the server, else exponential backoff.
            delay = exc.retry_after_seconds if isinstance(exc, _SitemapHttpError) else None
            sleep(delay or 2**attempt)
    raise AssertionError("unreachable")


def collect_robots(
    client: httpx.Client, site: str, *, sleep: Sleep = time.sleep
) -> tuple[SourceResult, RobotsRules | None]:
    """Fetch robots.txt. Google treats 4xx other than 429 as "no restrictions";
    429, 5xx or a transport error leaves the rules unknown, so the source fails."""
    try:
        response = request_with_retry(client, "GET", f"{site}/robots.txt", sleep=sleep)
    except httpx.HTTPError as exc:
        return failed("robots", exc), None
    if response.status_code == 200:
        rules = parse_robots(response.text)
    elif 400 <= response.status_code < 500 and response.status_code != 429:
        rules = RobotsRules()
    else:
        return failed("robots", f"robots.txt returned HTTP {response.status_code}"), None
    return SourceResult(
        name="robots",
        status="ok",
        data={"status": response.status_code, "sitemaps": rules.sitemaps},
    ), rules


def _check_url(
    result: SourceResult,
    url: str,
    alternates: dict[str, str],
    traced: Traced,
    robots: RobotsRules | None,
) -> dict[str, Any]:
    status = traced.first_status
    if robots is not None:  # unavailable robots.txt: the check stays unverified
        result.check(
            "url-robots-blocked", url, not robots.allowed("Googlebot", url), agent="Googlebot"
        )
    record: dict[str, Any] = {
        "url": url,
        "status": status,
        "hops": [h.__dict__ for h in traced.hops],
        "error": traced.error,
    }
    ok = status == 200 and traced.response is not None
    result.check(
        "url-status-not-200",
        url,
        not ok,
        status=status,
        error=traced.error,
        final_url=traced.final_url,
    )
    if not ok or traced.response is None:
        return record
    response = traced.response
    x_robots = response.headers.get_list("x-robots-tag")
    content_type = response.headers.get("content-type", "")
    meta = parse_html(response.text) if "html" in content_type else parse_html("")
    record.update(
        title=meta.title,
        description=meta.description,
        lang=meta.lang,
        canonicals=meta.canonicals,
        hreflang=meta.hreflang,
        robots=meta.robots,
        x_robots_tag=x_robots,
        jsonld_blocks=meta.jsonld_blocks,
    )
    result.check(
        "url-noindex",
        url,
        robots_noindex([*meta.robots, *(v.lower() for v in x_robots)]),
        meta_robots=meta.robots,
        x_robots_tag=x_robots,
    )
    canonical_ok = len(meta.canonicals) == 1 and _norm(meta.canonicals[0]) == _norm(url)
    result.check("url-canonical-not-self", url, not canonical_ok, canonicals=meta.canonicals)
    result.check(
        "url-hreflang-mismatch",
        url,
        _norm_map(meta.hreflang) != _norm_map(alternates),
        page=meta.hreflang,
        sitemap=alternates,
    )
    expected = expected_locale(url)
    result.check("url-lang-mismatch", url, meta.lang != expected, lang=meta.lang, expected=expected)
    result.check("url-title-missing", url, not meta.title)
    result.check("url-description-missing", url, not meta.description)
    result.check("url-jsonld-invalid", url, bool(meta.jsonld_errors), errors=meta.jsonld_errors)
    return record


def _check_duplicates(result: SourceResult, pages: list[dict[str, Any]]) -> None:
    # A locale with any page not fetched cannot prove a duplicate is gone, so its
    # pages are only evaluated when the locale's whole page set was read.
    incomplete = {expected_locale(p["url"]) for p in pages if "title" not in p}
    for field, rule in (("title", "duplicate-title"), ("description", "duplicate-description")):
        groups: dict[tuple[str, str], list[str]] = defaultdict(list)
        for page in pages:
            if "title" not in page:  # not fetched successfully
                continue
            value = page.get(field)
            if value:
                groups[(expected_locale(page["url"]), value)].append(page["url"])
            if expected_locale(page["url"]) not in incomplete:
                result.evaluated.add((rule, page["url"]))
        for (_, value), urls in groups.items():
            if len(urls) > 1:
                for url in urls:
                    result.check(rule, url, True, value=value, shared_with=sorted(urls))


def _check_hosts(result: SourceResult, client: httpx.Client, site: str, sleep: Sleep) -> None:
    host = urlsplit(site).netloc
    for variant in (f"http://{host}/", f"https://www.{host}/", f"http://www.{host}/"):
        traced = trace(client, variant, sleep=sleep)
        final = traced.final_url
        ok = (
            traced.error is None
            and traced.response is not None
            and traced.response.status_code == 200
            and final is not None
            and _norm(final) == _norm(site)
            and (traced.first_status in {301, 308})
        )
        result.check(
            "host-redirect",
            variant,
            not ok,
            hops=[h.__dict__ for h in traced.hops],
            error=traced.error,
        )


def _check_bots(result: SourceResult, client: httpx.Client, site: str, sleep: Sleep) -> None:
    for bot, ua in BOT_USER_AGENTS.items():
        for path in BOT_PATHS:
            scope = f"{site}{path} [{bot}]"
            try:
                status: int | None = request_with_retry(
                    client,
                    "GET",
                    site + path,
                    headers={"user-agent": f"{ua} {MONITOR_MARKER}/1.0"},
                    sleep=sleep,
                ).status_code
                error = None
            except httpx.HTTPError as exc:
                status, error = None, type(exc).__name__
            result.check("bot-blocked", scope, status != 200, status=status, error=error)


def _check_agent_docs(result: SourceResult, client: httpx.Client, site: str, sleep: Sleep) -> None:
    for path in AGENT_DOCS:
        try:
            response = request_with_retry(client, "GET", site + path, sleep=sleep)
            bad = response.status_code != 200 or not response.text.strip()
            detail: dict[str, Any] = {
                "status": response.status_code,
                "bytes": len(response.content),
            }
        except httpx.HTTPError as exc:
            bad, detail = True, {"error": type(exc).__name__}
        result.check("agent-doc-unavailable", site + path, bad, **detail)


def collect_site(
    client: httpx.Client, site: str, *, sleep: Sleep = time.sleep
) -> tuple[SourceResult, SourceResult]:
    """Return the ``site`` and ``robots`` source results."""
    robots_result, robots = collect_robots(client, site, sleep=sleep)
    sitemap_urls = (robots.sitemaps if robots else []) or [f"{site}/sitemap.xml"]
    result = SourceResult(name="site", status="ok")
    try:
        urls: dict[str, dict[str, str]] = {}
        fetched: list[str] = []
        for sitemap_url in sitemap_urls:
            found, done = _fetch_sitemaps_with_attempts(client, sitemap_url, sleep)
            for loc, alternates in found.items():
                urls.setdefault(loc, alternates)
            fetched.extend(done)
    except (httpx.HTTPError, SitemapError) as exc:
        out = failed("site", exc)
        out.check("sitemap-unavailable", SITE_SCOPE, True, error=out.error)
        return out, robots_result
    result.check("sitemap-unavailable", SITE_SCOPE, False)

    pages = []
    for url, alternates in urls.items():
        pages.append(_check_url(result, url, alternates, trace(client, url, sleep=sleep), robots))
    _check_duplicates(result, pages)
    _check_hosts(result, client, site, sleep)
    _check_bots(result, client, site, sleep)
    _check_agent_docs(result, client, site, sleep)
    result.data = {
        "sitemaps": fetched,
        "sitemap_url_count": len(urls),
        "fetched_ok": sum(1 for p in pages if p.get("status") == 200),
        "pages": pages,
    }
    return result, robots_result
