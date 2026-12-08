"""HTTP helpers: bounded retries with backoff and manual redirect tracing."""

from __future__ import annotations

import random
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from urllib.parse import urljoin

import httpx

RETRY_STATUSES = {429, 500, 502, 503, 504}
MAX_ATTEMPTS = 3
MAX_REDIRECTS = 5
MAX_RETRY_AFTER = 30.0

Sleep = Callable[[float], None]


def _retry_after(response: httpx.Response) -> float | None:
    value = response.headers.get("retry-after")
    if value is None:
        return None
    try:
        return min(float(value), MAX_RETRY_AFTER)
    except ValueError:
        return None


def request_with_retry(
    client: httpx.Client,
    method: str,
    url: str,
    *,
    sleep: Sleep = time.sleep,
    **kwargs: object,
) -> httpx.Response:
    """Send a request, retrying transport errors and 429/5xx up to MAX_ATTEMPTS."""
    last_exc: Exception | None = None
    for attempt in range(MAX_ATTEMPTS):
        try:
            response = client.request(method, url, **kwargs)  # type: ignore[arg-type]
        except httpx.TransportError as exc:
            last_exc = exc
            response = None
        if response is not None and (
            response.status_code not in RETRY_STATUSES or attempt == MAX_ATTEMPTS - 1
        ):
            return response
        if attempt < MAX_ATTEMPTS - 1:
            delay = (_retry_after(response) if response is not None else None) or (
                2**attempt + random.uniform(0, 0.5)
            )
            sleep(delay)
    assert last_exc is not None
    raise last_exc


@dataclass
class Hop:
    url: str
    status: int
    location: str | None = None


@dataclass
class Traced:
    hops: list[Hop] = field(default_factory=list)
    response: httpx.Response | None = None
    error: str | None = None

    @property
    def first_status(self) -> int | None:
        return self.hops[0].status if self.hops else None

    @property
    def final_url(self) -> str | None:
        return self.hops[-1].url if self.hops else None


def trace(
    client: httpx.Client,
    url: str,
    *,
    headers: dict[str, str] | None = None,
    sleep: Sleep = time.sleep,
) -> Traced:
    """GET ``url`` following redirects by hand, recording every hop (max 5)."""
    result = Traced()
    seen: set[str] = set()
    current = url
    for _ in range(MAX_REDIRECTS + 1):
        if current in seen:
            result.error = "redirect_loop"
            return result
        seen.add(current)
        try:
            response = request_with_retry(client, "GET", current, headers=headers, sleep=sleep)
        except httpx.HTTPError as exc:
            result.error = f"{type(exc).__name__}: {exc}"[:300]
            return result
        location = response.headers.get("location")
        result.hops.append(Hop(current, response.status_code, location))
        if response.is_redirect and location:
            current = urljoin(current, location)
            continue
        result.response = response
        return result
    result.error = "too_many_redirects"
    return result
