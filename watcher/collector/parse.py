"""Everything that knows the site's HTML: search results page -> ParsedPage. No I/O.

Card classes are generic utility classes, so selectors anchor on ids, data attributes
and element order instead. docs/site-check.md lists the facts these rely on.
"""
from __future__ import annotations

import json
import re
from datetime import UTC, date, datetime, time, timedelta
from typing import NamedTuple
from urllib.parse import urljoin

from selectolax.lexbor import LexborHTMLParser, LexborNode

from watcher.collector.links import BUILDER_ATTRIBUTES, canonical_name, code_parts
from watcher.config import BERLIN
from watcher.models import AdPage, AdSummary, Choice, PageFilters, ParsedPage, PriceType

BASE_URL = "https://www.kleinanzeigen.de"

# Page
RESULTS_LIST = "#srchrslt-adtable"
CARD = "#srchrslt-adtable article"
EMPTY_MARKER = "#saved-search-empty-result"
SUMMARY = "#srp-breadcrumb-summary"
CHIP = "[aria-label^='Filter '][aria-label$=' entfernen']"
CHIP_LABEL_RE = re.compile(r"Filter (.+) entfernen")
# Price and radius have no chip; the search form carries them in hidden inputs.
RADIUS_INPUT = "input[type=hidden][name=radius]"
MIN_PRICE_INPUT = "input[type=hidden][name=minPrice]"
MAX_PRICE_INPUT = "input[type=hidden][name=maxPrice]"
# "1 - 25 von 9.265 Ergebnissen ..."; the form without a range is a guess.
TOTAL_RE = re.compile(r"(?:[\d.]+\s*[-–]\s*[\d.]+\s+von\s+)?(\d[\d.]*)\s")

# Card
ID_ATTR = "data-adid"
URL_ATTR = "data-href"
TITLE = "h3 a"
SNIPPET = "h3 + p"
PRICE = "h3 ~ div p"
OLD_PRICE_CLASS = "line-through"
LOCATION = "svg[data-title=locationOutline] + span"
LOCATION_ROW_SPANS = "svg[data-title=locationOutline] ~ span"
POSTED = "svg[data-title=calendarOutline] + span"
IMAGE = "[data-image-container] img"
BADGE = "span, div"

URL_ID_RE = re.compile(r"/(\d+)(?:-\d+)*/?(?:[?#].*)?$")
PRICE_RE = re.compile(r"(\d[\d.]*)(?:,\d+)?\s*€")
VB_RE = re.compile(r"\bVB\b")
FREE_TEXT = "Zu verschenken"
DISTANCE_RE = re.compile(r"\(\D*(\d+(?:[.,]\d+)?)\s*km\)")
SHIPPING_BADGE = "Versand möglich"
# UNCONFIRMED: no wanted ad has been seen yet. Guess: a badge like "Direkt kaufen".
WANTED_BADGES = {"Gesuch", "Gesuche"}

# Ad photos; anything else in the image box is taken for a placeholder.
PHOTO_PREFIX = "https://img.kleinanzeigen.de/"
# The card shows rule=$_2 (200x150 box); $_59 is what the site calls xLargeUrl.
PHOTO_RULE_RE = re.compile(r"rule=\$_\d+\.")
PHOTO_RULE = "rule=$_59."

# The page's embedded data has more about each result: top ad, seller, all photos.
RESULTS_DATA = "astro-island[props*=resultAds]"

# Filters: what the page offers (FilterChips) and what it applied (the search form)
OFFERS_DATA = "astro-island[props*=browseMenus]"
FORM_DATA = "astro-island[props*=categoryName]"
CANONICAL = "link[rel=canonical]"
GLOBAL_FILTER_RE = re.compile(r"globalFilters\[(.+)\]")
# Link filter -> the hidden input that is filled when the site applied it.
FLAG_INPUTS = {"anbieter": "posterType", "anzeige": "adType", "versand": "shipping", "paketdienst": "shippingCarrier",
               "direktkaufen": "buyNowEnabled"}

# The ad's own page
AD_TITLE = "#viewad-title"
AD_TEXT = "#viewad-description-text"
AD_ATTRIBUTE = "#viewad-details .addetailslist--detail"
AD_VALUE = ".addetailslist--detail--value"
AD_POSITION = ("meta[property='og:latitude']", "meta[property='og:longitude']")
DELETED = "Gelöscht"  # seen in the title of a deleted ad, whose page otherwise stays

# Posting time
TIME_RE = re.compile(r"(Heute|Gestern),?\s*(\d{1,2}):(\d{2})")
DATE_RE = re.compile(r"(\d{1,2})\.(\d{1,2})\.(\d{4})")

# Block pages, looked up only when a page has neither results nor the empty marker.
# UNCONFIRMED: we have not been blocked yet, so these are common wordings.
BLOCK_ELEMENTS = (
    "iframe[src*=captcha], script[src*=captcha], [id*=captcha], [class*=captcha], "
    "#gdpr-banner, #consent-wall"
)
BLOCK_TEXT_RE = re.compile(
    r"captcha|access denied|zugriff (?:wurde )?(?:verweigert|gesperrt|blockiert)"
    r"|ip-(?:adresse|bereich)\b.{0,60}gesperrt|kein(?:e)? roboter|not a robot"
    r"|ungewöhnliche(?:n|r)? (?:aktivität|datenverkehr)|unusual traffic"
    r"|enable js and disable any ad blocker|alle akzeptieren|cookies akzeptieren",
    re.IGNORECASE | re.DOTALL,
)


def parse_page(html: str, now: datetime) -> ParsedPage:
    tree = LexborHTMLParser(html)
    chips = _chips(tree)
    if tree.css_first(EMPTY_MARKER):  # whatever cards it offers are not results
        return ParsedPage(total_count=0, chips=chips, is_empty=True)
    if not tree.css_first(RESULTS_LIST):
        return ParsedPage(total_count=_total(tree), chips=chips, is_blocked=_is_blocked(tree))

    extras = _extras(tree)
    parsed = [_card(node, now, extras) for node in tree.css(CARD)]
    cards = [card for card in parsed if card]
    return ParsedPage(
        cards=cards,
        parse_errors=len(parsed) - len(cards),
        total_count=_total(tree),
        chips=chips,
    )


def parse_filters(html: str) -> PageFilters:
    tree = LexborHTMLParser(html)
    form = _island(tree, FORM_DATA)
    menus = _island(tree, OFFERS_DATA).get("browseMenus") or {}
    hidden: dict[str, str] = {}
    for node in tree.css("input[type=hidden][name]"):
        value = (node.attributes.get("value") or "").strip()
        hidden[node.attributes["name"]] = hidden.get(node.attributes["name"]) or value

    applied = dict(form.get("globalFilters") or {})
    applied |= {m[1]: value for name, value in hidden.items() if (m := GLOBAL_FILTER_RE.fullmatch(name))}
    picks = {canonical_name(name): _values(value) for name, value in applied.items()}
    flags = {flag for flag, name in FLAG_INPUTS.items()
             if hidden.get(name) and not (flag == "direktkaufen" and hidden[name] == "false")}
    canonical = tree.css_first(CANONICAL)
    names = _category_names(form.get("categories") or [])
    return PageFilters(
        categories=_categories(menus.get("categoryMenu") or {}, names), category_names=names,
        attributes=_attributes(menus.get("attributeMenus") or []),
        words=hidden.get("keywords", ""),
        category=_id(hidden.get("categoryId")), place=_id(hidden.get("locationId")), radius=_id(hidden.get("radius")),
        picks={name: values for name, values in picks.items() if name in BUILDER_ATTRIBUTES and values},
        flags=frozenset(flags),
        link=(canonical.attributes.get("href") or "") if canonical else "")


def _id(value: str | None) -> int | None:
    return int(value) or None if value and value.isdecimal() else None


def _values(value) -> frozenset[str]:
    parts = value if isinstance(value, list) else str(value or "").split(",")
    return frozenset(str(p).strip() for p in parts if str(p).strip())


def _island(tree: LexborHTMLParser, selector: str) -> dict:
    """The props of the first matching component, or {} when they can't be read."""
    for node in tree.css(selector):
        try:
            return {key: _plain(pair) for key, pair in json.loads(node.attributes["props"]).items()}
        except (ValueError, AttributeError, TypeError, IndexError):
            continue
    return {}


def _plain(pair: list):
    """Embedded data stores every value as [type, value]: 1 is a list, 0 anything else, [0] is null."""
    kind, *rest = pair
    value = rest[0] if rest else None
    if kind == 1:
        return [_plain(item) for item in value]
    return {key: _plain(item) for key, item in value.items()} if isinstance(value, dict) else value


def _category_names(categories: list[dict], parent: str = "") -> dict[int, str]:
    """Number -> "Haus & Garten › Wohnzimmer", for the whole tree."""
    names = {}
    for item in categories:
        name = f"{parent} › {item['categoryName']}" if parent else item["categoryName"]
        names[item["id"]] = name
        names |= _category_names(item.get("children") or [], name)
    return names


def _categories(menu: dict, names: dict[int, str]) -> list[Choice]:
    counts: dict[int, int] = {}

    def walk(item: dict) -> None:
        for hidden in item.get("hiddenMenuItems") or []:
            counts[hidden["categoryId"]] = hidden["count"]
        for child in item.get("menuItems") or []:
            parts = code_parts(child.get("url") or "")
            if parts and parts.category:
                counts[parts.category] = child["count"]
            walk(child)
    walk(menu)
    found = [Choice(str(number), names[number], count) for number, count in counts.items() if count and number in names]
    return sorted(found, key=lambda c: -c.count)


def _attributes(menus: list[dict]) -> dict[str, list[Choice]]:
    """A menu that is already filtered offers only "Alle", which has no key, so it comes out missing."""
    found: dict[str, list[Choice]] = {}
    for menu in menus:
        for item in menu.get("menuItems") or []:
            parts, key = code_parts(item.get("url") or ""), item.get("key")
            # The value's own link names the attribute; the menu's label could be anything.
            name = next((n for n, values in parts.picks.items() if key in values), None) if parts and key else None
            if name:
                found.setdefault(name, []).append(Choice(key, item["localizedName"], item["count"]))
    return {name: sorted(choices, key=lambda c: -c.count) for name, choices in found.items()}


def parse_posted(text: str, now: datetime) -> tuple[datetime | None, bool]:
    """Card time -> (aware Berlin datetime or None, True when only a date was shown)."""
    text = text.strip()
    if match := TIME_RE.fullmatch(text):
        word, hour, minute = match.groups()
        day = now.astimezone(BERLIN).date() - timedelta(days=word == "Gestern")
        try:
            return _berlin(day, time(int(hour), int(minute)), now), False
        except ValueError:
            return None, False
    if match := DATE_RE.fullmatch(text):
        day, month, year = map(int, match.groups())
        try:
            return datetime(year, month, day, tzinfo=BERLIN), True
        except ValueError:
            return None, False
    return None, False


def _berlin(day: date, clock: time, now: datetime) -> datetime:
    """In the repeated autumn hour, take the later reading unless it is in the future."""
    local = datetime.combine(day, clock, BERLIN)
    later = local.replace(fold=1)
    # Compare in UTC: Python ignores fold between datetimes of the same zone.
    if local.utcoffset() > later.utcoffset() and later.astimezone(UTC) <= now.astimezone(UTC):
        return later
    return local


def parse_ad(html: str) -> AdPage:
    """The ad's own page. Without a title it is no ad page."""
    tree = LexborHTMLParser(html)
    title = _text(tree.css_first(AD_TITLE))
    if not title:
        return AdPage(is_blocked=_is_blocked(tree))
    text = tree.css_first(AD_TEXT)
    attributes = {}
    for node in tree.css(AD_ATTRIBUTE):
        name, value = " ".join(node.text(deep=False).split()), _text(node.css_first(AD_VALUE))
        if name and value:
            attributes[name] = value
    try:
        position = tuple(float(tree.css_first(p).attributes["content"]) for p in AD_POSITION)
    except (AttributeError, KeyError, TypeError, ValueError):
        position = None
    return AdPage(title, " ".join(text.text(separator=" ").split()) if text else "", attributes, position)


def _card(node: LexborNode, now: datetime, extras: dict[str, _Extra]) -> AdSummary | None:
    link = node.css_first(TITLE)
    title = _text(link)
    href = node.attributes.get(URL_ATTR) or (link.attributes.get("href") if link else None)
    url_id = URL_ID_RE.search(href or "")
    ad_id = node.attributes.get(ID_ATTR) or (url_id and url_id[1])
    if not (ad_id and href and title):
        return None

    price_eur, price_type = _price(node)
    posted = node.css_first(POSTED)
    posted_at, date_only = parse_posted(_text(posted), now)
    badges = _badges(node)
    extra = extras.get(ad_id, _Extra())
    return AdSummary(
        ad_id=ad_id,
        url=urljoin(BASE_URL, href),
        title=title,
        price_eur=price_eur,
        price_type=price_type,
        location_text=_text(node.css_first(LOCATION)),
        distance_km=_distance(node),
        posted_at=posted_at,
        posted_date_only=date_only,
        snippet=_text(node.css_first(SNIPPET)),
        thumb_url=_photo(node),
        shipping=SHIPPING_BADGE in badges,
        is_top=extra.top or posted is None,
        is_wanted=not badges.isdisjoint(WANTED_BADGES),
        commercial=extra.commercial,
        photos=extra.photos,
    )


def _text(node: LexborNode | None) -> str:
    return " ".join(node.text().split()) if node else ""


def _number(text: str) -> int:
    return int(text.replace(".", ""))


def _price(card: LexborNode) -> tuple[int | None, PriceType]:
    current = (p for p in card.css(PRICE) if OLD_PRICE_CLASS not in (p.attributes.get("class") or ""))
    text = _text(next(current, None))
    if FREE_TEXT in text:
        return None, PriceType.FREE
    amount = PRICE_RE.search(text)
    euros = _number(amount[1]) if amount else None
    if VB_RE.search(text):
        return euros, PriceType.VB
    return euros, PriceType.UNKNOWN if euros is None else PriceType.FIXED


def _distance(card: LexborNode) -> float | None:
    for span in card.css(LOCATION_ROW_SPANS):
        if match := DISTANCE_RE.fullmatch(_text(span)):
            return float(match[1].replace(",", "."))
    return None


def _photo(card: LexborNode) -> str | None:
    image = card.css_first(IMAGE)
    src = (image.attributes.get("src") or "") if image else ""
    return PHOTO_RULE_RE.sub(lambda _: PHOTO_RULE, src) if src.startswith(PHOTO_PREFIX) else None


def _badges(card: LexborNode) -> set[str]:
    """Labels on the card. Seller text cannot get in: it sits in <p> and <a>."""
    return {n.text(deep=False).strip() for n in card.css(BADGE) if n.parent.tag != "a"}


class _Extra(NamedTuple):
    top: bool = False
    commercial: bool = False
    photos: tuple[str, ...] = ()


def _extras(tree: LexborHTMLParser) -> dict[str, _Extra]:
    """By ad ID, from the embedded data, where every value is a [type, value] pair."""
    found = {}
    for island in tree.css(RESULTS_DATA):
        try:
            entries = _plain(json.loads(island.attributes["props"])["resultAds"])
        except (ValueError, KeyError, TypeError, IndexError):
            continue  # a missing timestamp still marks top ads
        for entry in entries:
            ad = entry.get("organicAdPreview") if isinstance(entry, dict) else None
            if not ad or "id" not in ad:
                continue
            photos = [i.get("xLargeUrl") for i in ad.get("imageList") or [] if isinstance(i, dict)]
            found[str(ad["id"])] = _Extra(bool(ad.get("topAd")), ad.get("posterType") == "COMMERCIAL",
                                          tuple(u for u in photos if u and u.startswith(PHOTO_PREFIX)))
    return found


def _total(tree: LexborHTMLParser) -> int | None:
    match = TOTAL_RE.match(_text(tree.css_first(SUMMARY)))
    return _number(match[1]) if match else None


def _chips(tree: LexborHTMLParser) -> list[str]:
    """Filters the page offers to remove, then radius and price."""
    labels = (CHIP_LABEL_RE.fullmatch(n.attributes["aria-label"]) for n in tree.css(CHIP))
    chips = [match[1].strip() for match in labels if match]
    if radius := _input(tree, RADIUS_INPUT):
        chips.append(f"Umkreis {radius} km")
    low, high = _input(tree, MIN_PRICE_INPUT), _input(tree, MAX_PRICE_INPUT)
    if low and high:
        chips.append(f"{low}–{high} €")
    elif low or high:
        chips.append(f"ab {low} €" if low else f"bis {high} €")
    return list(dict.fromkeys(chips))


def _input(tree: LexborHTMLParser, selector: str) -> str:
    node = tree.css_first(selector)
    value = (node.attributes.get("value") or "").strip() if node else ""
    return "" if value == "0" else value


def _is_blocked(tree: LexborHTMLParser) -> bool:
    if tree.css_first(BLOCK_ELEMENTS):
        return True
    title = _text(tree.css_first("title"))
    tree.strip_tags(["script", "style"])  # normal pages mention consent in scripts
    return bool(BLOCK_TEXT_RE.search(f"{title} {_text(tree.body)}"))
