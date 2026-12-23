"""Reads public pages, slowly and one at a time."""
from __future__ import annotations

import asyncio
import random
import time
from collections.abc import Callable
from typing import Protocol
from urllib.parse import urljoin

import httpx

from ..models import FetchResult
from .links import is_allowed_url

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
                  "Chrome/143.0.0.0 Safari/537.36",
    "Accept-Language": "de-DE,de;q=0.9",
    "Accept": "text/html,application/xhtml+xml;q=0.9,*/*;q=0.8",
}
MAX_REDIRECTS = 5


class FetchError(Exception):
    """Network trouble or an unusable answer. Not a block."""


class Fetcher(Protocol):
    async def get(self, url: str) -> FetchResult: ...


class Pacer:
    """Keeps a random gap between any two site requests, whoever makes them."""

    def __init__(self, min_delay: float, max_delay: float):
        self.min_delay, self.max_delay = min_delay, max_delay
        self._lock = asyncio.Lock()
        self._ready_at = 0.0

    async def __aenter__(self) -> None:
        await self._lock.acquire()
        try:
            await asyncio.sleep(max(0.0, self._ready_at - time.monotonic()))
        except BaseException:
            self._lock.release()
            raise

    async def __aexit__(self, *_) -> None:
        self._ready_at = time.monotonic() + random.uniform(self.min_delay, self.max_delay)
        self._lock.release()


class HttpFetcher:
    """Use as `async with`; cookies live only as long as the block, i.e. one run."""

    def __init__(self, pacer: Pacer, *, allow: Callable[[str], bool] = is_allowed_url,
                 transport: httpx.AsyncBaseTransport | None = None):
        self._pacer, self._allow = pacer, allow
        self._client = httpx.AsyncClient(headers=HEADERS, timeout=20, follow_redirects=False, transport=transport)

    async def __aenter__(self) -> HttpFetcher:
        return self

    async def __aexit__(self, *_) -> None:
        await self._client.aclose()

    async def get(self, url: str) -> FetchResult:
        # Redirects are followed by hand so that every hop is host-checked before it is requested.
        for _ in range(MAX_REDIRECTS + 1):
            if not self._allow(url):
                raise FetchError("the link leads away from kleinanzeigen.de")
            try:
                async with self._pacer:
                    r = await self._client.get(url)
            except (httpx.HTTPError, httpx.InvalidURL) as e:
                raise FetchError(f"{type(e).__name__}: {e}") from e
            if r.has_redirect_location:
                url = urljoin(url, r.headers["location"])
                continue
            return FetchResult(r.status_code, r.text, url)
        raise FetchError("too many redirects")
