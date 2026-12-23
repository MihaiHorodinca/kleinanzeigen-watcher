"""Loads the results for a search being built, and checks that the site applied what was asked."""
from __future__ import annotations

from dataclasses import dataclass
from urllib.parse import unquote

from ..models import PageFilters
from .collect import Blocked, fetch_page_and_html
from .fetch import Fetcher, FetchError
from .links import BUILDER_ATTRIBUTES, COLOUR, CONDITION, MATERIAL, LinkError, Query, build_link, code_parts, fold
from .parse import parse_filters

LABELS = {MATERIAL: "Material", COLOUR: "Colour", CONDITION: "Condition"}


@dataclass(frozen=True)
class Checked:
    """A page whose filters are exactly the ones asked for."""
    link: str
    filter_summary: str
    total: int | None
    sample_titles: list[str]
    offers: PageFilters


async def check(fetcher: Fetcher, query: Query) -> Checked:
    """One page. Raises LinkError with a hint for the owner; no results is fine."""
    link = build_link(query)
    try:
        page, html = await fetch_page_and_html(fetcher, link)
    except Blocked as e:
        raise LinkError(f"Kleinanzeigen did not show the results ({e}). Try again later.") from e
    except FetchError as e:
        raise LinkError(f"Could not load the results: {e}") from e
    offers = parse_filters(html)
    if wrong := differences(query, offers):
        raise LinkError(f"Kleinanzeigen did not apply: {', '.join(wrong)}.")
    # Same summary as for a shared link; the search words have no chip on the page.
    chips = [f"„{query.words.replace('-', ' ')}“"] * bool(query.words) + page.chips
    return Checked(link, " · ".join(chips), 0 if page.is_empty else page.total_count,
                   [a.title for a in page.cards if not a.is_top][:3], offers)


def differences(asked: Query, page: PageFilters) -> list[str]:
    """What the page does not confirm. The site drops filters without saying so, which shows too many ads."""
    wrong = []
    if fold(asked.words) != fold(page.words):
        wrong.append("the search words")
    if asked.category != page.category:
        wrong.append("the category")
    if asked.place != page.place:
        wrong.append("the place")
    if asked.place and (asked.radius or None) != page.radius:
        wrong.append("the radius")
    for name in BUILDER_ATTRIBUTES:
        if set(asked.picks.get(name, ())) != page.picks.get(name, frozenset()):
            wrong.append(LABELS[name].lower())
    wrong += [f for f in asked.filters if f.partition(":")[0] not in page.flags]
    # Other attributes have no form field we know, but the page's own address lists what is in effect.
    own = code_parts(page.link)
    in_effect = {_decoded(a) for a in own.attributes} if own else set()
    wrong += [unquote(a) for a in asked.attributes if _decoded(a) not in in_effect]
    return wrong


def _decoded(attribute: str) -> tuple[str, frozenset[str]]:
    name, _, values = attribute.partition(":")
    return name, frozenset(unquote(v) for v in values.split(","))
