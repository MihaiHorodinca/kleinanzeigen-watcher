"""Loads the page of an ad that is about to get a card."""
from __future__ import annotations

from ..models import AdPage, AdSummary
from .collect import Blocked
from .fetch import Fetcher, FetchError
from .parse import DELETED, parse_ad


async def load_ad(fetcher: Fetcher, ad: AdSummary) -> AdPage | None:
    """None when the ad no longer exists. Raises Blocked, or FetchError for anything else."""
    r = await fetcher.get(ad.url)
    if r.status in (403, 429):
        raise Blocked(f"HTTP {r.status} on an ad page")
    if r.status in (404, 410) or (r.status == 200 and "/s-anzeige/" not in r.final_url):
        return None
    if r.status != 200:
        raise FetchError(f"HTTP {r.status}")
    page = parse_ad(r.html)
    if page.is_blocked:
        raise Blocked("captcha or consent page instead of an ad")
    if not page.title:
        raise FetchError("the ad page has no ad")
    if DELETED in page.title and DELETED not in ad.title:  # the site adds the word to the title
        return None
    return page
