"""Everything that knows the site's HTML: search results page -> ParsedPage. No I/O.

Card classes are generic utility classes, so selectors anchor on ids, data attributes
and element order instead. docs/site-check.md lists the facts these rely on.
"""
from __future__ import annotations

import json
import re
from datetime import UTC, date, datetime, time, timedelta
from urllib.parse import urljoin

from selectolax.lexbor import LexborHTMLParser, LexborNode

from watcher.config import BERLIN
from watcher.models import AdSummary, ParsedPage, PriceType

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

# Top ads: the page's embedded data has a topAd flag for each result.
RESULTS_DATA = "astro-island[props*=resultAds]"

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

    top_ids = _top_ids(tree)
    parsed = [_card(node, now, top_ids) for node in tree.css(CARD)]
    cards = [card for card in parsed if card]
    return ParsedPage(
        cards=cards,
        parse_errors=len(parsed) - len(cards),
        total_count=_total(tree),
        chips=chips,
    )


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


def _card(node: LexborNode, now: datetime, top_ids: set[str]) -> AdSummary | None:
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
        is_top=ad_id in top_ids or posted is None,
        is_wanted=not badges.isdisjoint(WANTED_BADGES),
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


def _top_ids(tree: LexborHTMLParser) -> set[str]:
    """Ids flagged topAd in the embedded data, where every value is a [type, value] pair."""
    ids = set()
    for island in tree.css(RESULTS_DATA):
        try:
            for _, entry in json.loads(island.attributes["props"])["resultAds"][1]:
                ad = entry["organicAdPreview"][1]
                if ad["topAd"][1]:
                    ids.add(str(ad["id"][1]))
        except (ValueError, KeyError, TypeError, IndexError):
            continue  # a missing timestamp still marks top ads
    return ids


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
