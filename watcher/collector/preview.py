"""Checks a shared link before it becomes a search."""
from __future__ import annotations

from dataclasses import dataclass

from .collect import Blocked, fetch_page
from .fetch import Fetcher, FetchError
from .links import LinkError, extract_url, is_allowed_url, parse_link, search_terms


@dataclass(frozen=True)
class Preview:
    link: str
    source_link: str
    min_price: int | None
    max_price: int | None
    filter_summary: str
    total: int | None
    sample_titles: list[str]
    warnings: list[str]


async def preview(fetcher: Fetcher, text: str) -> Preview:
    """Raises LinkError with a hint for the owner."""
    source = extract_url(text)
    if not source or not is_allowed_url(source):
        raise LinkError("I need a search link from kleinanzeigen.de.")
    try:
        try:
            found = parse_link(source)
        except LinkError:
            # App share links may be short links; only their target tells what they are.
            if "/m-" in source or "/s-anzeige/" in source:
                raise
            target = (await fetcher.get(source)).final_url
            if target == source:
                raise
            found = parse_link(target)
        page = await fetch_page(fetcher, found.link)
    except Blocked as e:
        raise LinkError(f"Kleinanzeigen did not show the results ({e}). Try again later.") from e
    except FetchError as e:
        raise LinkError(f"Could not open the link: {e}") from e
    if not page.cards or page.is_empty:
        raise LinkError("This search shows no results right now. Loosen its filters and share it again.")
    warnings = []
    if not found.has_location:
        warnings.append("No location: this covers all of Germany.")
    if (found.radius_km or 0) > 50:
        warnings.append(f"Large radius: {found.radius_km} km.")
    # The site has no chip for the search terms, so they come from the link.
    chips = [f"„{t}“" for t in [search_terms(found.link)] if t] + page.chips
    return Preview(found.link, source, found.min_price, found.max_price, " · ".join(chips),
                   page.total_count, [a.title for a in page.cards if not a.is_top][:3], warnings)
