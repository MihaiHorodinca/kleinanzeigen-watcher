"""Kleinanzeigen search links: validate, normalise, page and re-radius. Pure, no I/O."""
from __future__ import annotations

import re
from dataclasses import dataclass
from urllib.parse import quote, unquote, urlsplit

BASE = "https://www.kleinanzeigen.de"
SORT = "sortierung:neuste"

_HOST = re.compile(r"(?:[a-z0-9-]+\.)*kleinanzeigen\.de")
_URL = re.compile(
    r"https?://[^\s<>\"]+"
    r"|(?<![\w@./-])(?:[\w-]+\.)*kleinanzeigen\.de(?![\w@:-]|\.\w)(?:[/?#][^\s<>\"]*)?",
    re.IGNORECASE,
)
_TRAILING = ".,;:!?)]}'*»«“”„’…"
_FILTER = re.compile(r"[a-z_]+:.*")
_PRICE = re.compile(r"preis:(\d*):(\d*)")
_CODE = re.compile(r"(?=[kcl])(?P<k>k0)?(?P<c>c\d+)?(?P<l>l\d+)?(?:r(?P<r>\d+))?(?P<attrs>\+.*)?")


class LinkError(ValueError):
    """The message is shown to the owner in Telegram."""


@dataclass(frozen=True)
class SearchLink:
    link: str
    min_price: int | None
    max_price: int | None
    radius_km: int | None
    has_location: bool


def extract_url(text: str) -> str | None:
    """First URL in shared text; a bare kleinanzeigen.de address gets https:// added."""
    m = _URL.search(text)
    if not m:
        return None
    url = m[0].rstrip(_TRAILING)
    return url if re.match(r"https?://", url, re.IGNORECASE) else f"https://{url}"


def is_allowed_url(url: str) -> bool:
    # urlsplit silently drops tabs and newlines, so what we check could differ from what is fetched
    if re.search(r"[\s\x00-\x1f\\]", url):
        return False
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        return False
    default_port = {"https": 443, "http": 80}.get(parts.scheme)
    return (
        default_port is not None
        and port in (None, default_port)
        and "@" not in parts.netloc
        and _HOST.fullmatch(parts.hostname or "") is not None
    )


def parse_link(url: str) -> SearchLink:
    url = url.strip()
    if "://" not in url:
        url = f"https://{url}"
    if not is_allowed_url(url):
        raise LinkError("That is not a kleinanzeigen.de link. Share a search from kleinanzeigen.de.")
    path = urlsplit(url).path
    if path.startswith(("/m-suche-verwenden", "/m-meine-suchen")):
        raise LinkError(
            "Saved searches only work when logged in. Open the search on kleinanzeigen.de "
            "and share the link of the results page instead."
        )
    if path.startswith("/s-anzeige/"):
        raise LinkError("That is a single ad. Share the link of a search results page instead.")

    names, code = _split(path)
    pos = _insert_at(names, code)
    low = high = None
    kept: list[str] = []
    for name in names:
        if name.startswith("preis:"):
            m = _PRICE.fullmatch(name)
            if not m:
                raise LinkError("I can't read the price range in that link. Remove it and share again.")
            low, high = (int(v) if v else None for v in m.groups())
        elif not name.startswith(("sortierung:", "seite:")):
            kept.append(name)
    # Everything dropped is a filter, and pos is at or before the first one, so it still fits.
    kept.insert(pos, SORT)

    return SearchLink(
        link=_join(kept, code[0]),
        min_price=low,
        max_price=high,
        radius_km=int(code["r"]) if code["r"] else None,
        has_location=code["l"] is not None,
    )


def page_url(link: str, page: int) -> str:
    if page <= 1:
        return link
    names, code = _split(urlsplit(link).path)
    names = [n for n in names if not n.startswith("seite:")]
    filters = [i for i, n in enumerate(names) if _FILTER.fullmatch(n)]
    # The site puts the page after the other filters and before the search terms.
    names.insert(filters[-1] + 1 if filters else _insert_at(names, code), f"seite:{page}")
    return _join(names, code[0])


def with_radius(link: str, km: int | None) -> str:
    """Set the radius; None or 0 removes it."""
    names, code = _split(urlsplit(link).path)
    if not code["l"]:
        raise LinkError("This search has no location, so a radius can't be set. Use Replace link.")
    if km is not None and km < 0:
        raise LinkError("The radius can't be negative.")
    head = (code["k"] or "") + (code["c"] or "") + code["l"]
    return _join(names, head + (f"r{km}" if km else "") + (code["attrs"] or ""))


def search_terms(link: str) -> str | None:
    """The words searched for, if any: k0 in the code marks the segment before it as search terms."""
    names, code = _split(urlsplit(link).path)
    return unquote(names[-1]).replace("-", " ") if code["k"] else None


def _split(path: str) -> tuple[list[str], re.Match[str]]:
    """Path segments without the leading "s-", and the matched code segment."""
    # "s-" prefixes the whole path, not the first name: the site writes /s-preis:20:100/kommode/k0.
    if path.startswith("/s-"):
        *names, last = [s for s in path[3:].split("/") if s] or [""]
        code = _CODE.fullmatch(last)
        if names and code:
            return names, code
    raise LinkError("That page is not a search. Share the link of a search results page.")


def _insert_at(names: list[str], code: re.Match[str]) -> int:
    """Where filters go: with existing ones, else before the search terms."""
    for i, name in enumerate(names):
        if _FILTER.fullmatch(name):
            return i
    return len(names) - 1 if code["k"] else len(names)


def _join(names: list[str], code: str) -> str:
    return f"{BASE}/s-" + quote("/".join([*names, code]), safe="/%:+,;=!$&'()*@~")
