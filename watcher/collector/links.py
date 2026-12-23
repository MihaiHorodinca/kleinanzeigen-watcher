"""Kleinanzeigen search links: validate, normalise, page and re-radius. Pure, no I/O."""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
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


# The attributes the search builder knows. A page may call them by either name.
COLOUR, MATERIAL, CONDITION = "global.farbe", "global.material", "global.zustand"
BUILDER_ATTRIBUTES = (COLOUR, MATERIAL, CONDITION)
_ALIASES = {"global.color": COLOUR, "global.condition": CONDITION}

WORDS_MAX = 60
_NUMBER = r"(?:\d{1,3}(?:\.\d{3}){1,2}|\d{1,7})"
_TAIL_PRICE = re.compile(rf"(?:^|\s)bis\s+({_NUMBER})\s*(?:€|euro)?$", re.IGNORECASE)
_TAIL_RADIUS = re.compile(r"(?:^|\s)(\d{1,4})\s*km$", re.IGNORECASE)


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


# ---------------------------------------------------------------- the search builder

@dataclass(frozen=True)
class Wish:
    """A search typed as text."""
    words: str
    max_price: int | None = None
    radius_km: int | None = None


def parse_wish(text: str) -> Wish:
    """`Lampe Messing bis 1.200 € 20 km`: price and radius count only at the end, in either order."""
    text = unicodedata.normalize("NFC", text).strip()
    price = radius = None
    while True:
        if price is None and (m := _TAIL_PRICE.search(text)):
            price = int(m[1].replace(".", ""))
        elif radius is None and (m := _TAIL_RADIUS.search(text)):
            radius = int(m[1])
        else:
            break
        text = text[:m.start()].rstrip()
    # Only letters and digits, so nothing typed can act as a separator in the link.
    words = " ".join("".join(c if c.isalnum() else " " for c in text.lower()).split())
    if not words:
        raise LinkError("What are you looking for? Send it like: kommode bis 50")
    if len(words) > WORDS_MAX:
        raise LinkError(f"That is too long. Send up to {WORDS_MAX} characters.")
    if radius is not None and not 1 <= radius <= 200:
        raise LinkError("The radius must be from 1 to 200 km.")
    return Wish(words, price, radius)


@dataclass(frozen=True)
class Query:
    """A search link taken apart. The builder changes the first five fields and keeps the rest."""
    words: str = ""  # as in the link, joined with "-"
    category: int | None = None
    place: int | None = None
    radius: int | None = None
    picks: dict[str, tuple[str, ...]] = field(default_factory=dict)  # only BUILDER_ATTRIBUTES
    place_name: str = ""  # decoration: the site goes by the number
    filters: tuple[str, ...] = ()  # e.g. "anbieter:privat"
    attributes: tuple[str, ...] = ()  # e.g. "tv_video.art_s:fernseher", encoded as in the link

    def same_results(self, other: Query) -> bool:
        def key(q: Query):
            return (q.words, q.category, q.place, q.radius, {k: set(v) for k, v in q.picks.items() if v},
                    set(q.filters), set(q.attributes))
        return key(self) == key(other)


def build_link(q: Query) -> str:
    names = [_slug(q.place_name) or "ort"] if q.place else []
    names += [SORT, *q.filters]
    if q.words:
        names.append(quote(q.words, safe="-"))
    code = ("k0" if q.words else "") + (f"c{q.category}" if q.category else "")
    code += (f"l{q.place}" if q.place else "") + (f"r{q.radius}" if q.radius else "")
    picks = [f"{name}:{','.join(quote(v, safe='') for v in values)}" for name, values in q.picks.items() if values]
    code += "".join(f"+{a}" for a in sorted([*q.attributes, *picks]))
    return _join(names, code)


def read_link(link: str) -> Query:
    """The inverse of `build_link`, for a link that has been through `parse_link`."""
    names, code = _split(urlsplit(link).path)
    filters = [n for n in names if _FILTER.fullmatch(n)]
    plain = [n for n in names if not _FILTER.fullmatch(n)]
    words = unquote(plain.pop()) if code["k"] and plain else ""
    picks, others = split_attributes(code["attrs"] or "")
    return Query(
        words=words, category=int(code["c"][1:]) if code["c"] else None,
        place=int(code["l"][1:]) if code["l"] else None, radius=int(code["r"]) if code["r"] else None, picks=picks,
        place_name=unquote(plain[-1]).replace("-", " ").title() if code["l"] and plain else "",
        filters=tuple(f for f in filters if not f.startswith(("sortierung:", "seite:", "preis:"))), attributes=others)


def split_attributes(attrs: str) -> tuple[dict[str, tuple[str, ...]], tuple[str, ...]]:
    """`+a:x,y+b:z` -> the builder's own attributes with decoded values, and the others as they are."""
    picks: dict[str, tuple[str, ...]] = {}
    others = []
    for part in filter(None, attrs.split("+")):
        name, _, values = part.partition(":")
        name = canonical_name(name)
        if name in BUILDER_ATTRIBUTES:
            picks[name] = tuple(unquote(v) for v in values.split(",") if v)
        else:
            others.append(part)
    return picks, tuple(others)


def canonical_name(attribute: str) -> str:
    return _ALIASES.get(attribute, attribute)


def code_parts(url: str) -> Query | None:
    """What a link found on a page asks for; None when it is no search link."""
    try:
        return read_link(url)
    except LinkError:
        return None


def fold(text: str) -> str:
    """Words in plain lower case, for comparing what two sides wrote."""
    text = unquote(unicodedata.normalize("NFC", text)).casefold()
    return " ".join("".join(c if c.isalnum() else " " for c in text).split())


def _slug(name: str) -> str:
    name = fold(name).translate({ord("ä"): "ae", ord("ö"): "oe", ord("ü"): "ue"})
    return quote(name.replace(" ", "-"), safe="-")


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
