"""Types shared by every module. No I/O and no site knowledge here."""
from __future__ import annotations

from dataclasses import dataclass, field, replace
from datetime import datetime
from enum import StrEnum


class PriceType(StrEnum):
    FIXED = "fixed"
    VB = "vb"
    FREE = "free"
    UNKNOWN = "unknown"


class MatchStatus(StrEnum):
    NEW = "new"
    REJECTED = "rejected_rule"
    BASELINE = "seen_baseline"
    DUPLICATE = "duplicate"  # already queued or sent through another search
    QUEUED = "notify_queued"
    NOTIFIED = "notified"
    FAILED = "notify_failed"
    GONE = "gone"  # deleted before its card was sent


class SearchState(StrEnum):
    ACTIVE = "active"
    PAUSED = "paused"
    ARCHIVED = "archived"


@dataclass(frozen=True, slots=True)
class Score:
    """The AI's judgement of one ad."""
    value: int  # 0-10, taste only
    reason: str
    bargain: bool = False


@dataclass(frozen=True, slots=True)
class AdSummary:
    ad_id: str
    url: str
    title: str
    price_eur: int | None = None
    price_type: PriceType = PriceType.UNKNOWN
    location_text: str = ""
    distance_km: float | None = None
    posted_at: datetime | None = None  # timezone-aware; None on paid top ads
    posted_date_only: bool = False  # True when the card showed only DD.MM.YYYY
    snippet: str = ""
    thumb_url: str | None = None
    shipping: bool = False
    is_top: bool = False
    is_wanted: bool = False  # the card is marked as a wanted ad ("Gesuch")
    commercial: bool = False
    photos: tuple[str, ...] = ()
    # From the ad's own page; see AdPage
    page_state: str | None = None  # None: not loaded | ok | failed | gone
    description: str = ""
    attributes: dict[str, str] = field(default_factory=dict)
    position: tuple[float, float] | None = None
    score: Score | None = None


@dataclass(frozen=True, slots=True)
class AdPage:
    """What the ad's own page adds."""
    title: str = ""
    description: str = ""
    attributes: dict[str, str] = field(default_factory=dict)  # as named on the site, e.g. "Zustand"
    position: tuple[float, float] | None = None  # latitude, longitude
    is_blocked: bool = False


@dataclass(frozen=True, slots=True)
class ParsedPage:
    cards: list[AdSummary] = field(default_factory=list)
    parse_errors: int = 0  # cards missing ad_id, url or title
    total_count: int | None = None  # "1 - 25 von 9.265" -> 9265
    chips: list[str] = field(default_factory=list)  # active filters, readable
    is_empty: bool = False  # the site explicitly says "no results"
    is_blocked: bool = False  # captcha, consent wall or access-denied page


@dataclass(frozen=True, slots=True)
class Choice:
    """One value a results page offers for a filter."""
    key: str  # what goes into the link: a category number or an attribute value
    name: str
    count: int = 0


@dataclass(frozen=True, slots=True)
class PageFilters:
    """What a results page offers and what it says it applied. Attribute names are the link's."""
    categories: list[Choice] = field(default_factory=list)  # most results first
    attributes: dict[str, list[Choice]] = field(default_factory=dict)
    category_names: dict[int, str] = field(default_factory=dict)  # every category the site has
    words: str = ""
    category: int | None = None
    place: int | None = None
    radius: int | None = None
    picks: dict[str, frozenset[str]] = field(default_factory=dict)
    flags: frozenset[str] = frozenset()  # link filters in effect, e.g. "anbieter"
    link: str = ""  # the page's own address for these results


@dataclass(frozen=True, slots=True)
class FetchResult:
    status: int
    html: str
    final_url: str


@dataclass(frozen=True, slots=True)
class Search:
    id: int
    name: str
    state: SearchState
    link: str
    source_link: str
    filter_summary: str = ""
    min_price_eur: int | None = None
    max_price_eur: int | None = None
    allow_vb_without_price: bool = True
    allow_free: bool = True
    block_words: tuple[str, ...] = ()
    block_in_snippet: bool = False
    required_words: tuple[str, ...] = ()
    initial_lookback: int = 25
    version: int = 1
    first_run_done: bool = False
    baseline_before: datetime | None = None  # unseen ads posted earlier are never sent
    zero_streak: int = 0
    last_run_at: datetime | None = None
    last_new_ads: int | None = None
    created_at: datetime | None = None
    channel_id: int | None = None  # its Discord channel, once it has one
    wishes: str = ""  # for the AI reviewer; not a rule, so not part of the versions

    def with_changes(self, **changes) -> Search:
        return replace(self, **changes)


@dataclass(frozen=True, slots=True)
class NewSearch:
    name: str
    link: str
    source_link: str
    filter_summary: str = ""
    min_price_eur: int | None = None
    max_price_eur: int | None = None
    allow_vb_without_price: bool = True
    allow_free: bool = True
    block_words: tuple[str, ...] = ()
    block_in_snippet: bool = False
    required_words: tuple[str, ...] = ()
    initial_lookback: int = 25


@dataclass(frozen=True, slots=True)
class Queued:
    """One queued notification, joined with its ad when it has one."""
    id: int
    kind: str  # match | header | alert
    batch: str | None  # starter | regular, for matches
    text: str | None  # headers and alerts
    attempts: int
    search_id: int | None = None  # None for alerts
    ad: AdSummary | None = None
    silent: bool = False


@dataclass(slots=True)
class RunStats:
    run_id: int = 0
    outcome: str = "ok"  # ok | blocked | error | skipped
    pages_fetched: int = 0
    cards_parsed: int = 0
    parse_errors: int = 0
    new_ads: int = 0
    top_skipped: int = 0
    rejected: int = 0
    notified: int = 0
    error: str | None = None
    zero_card_searches: list[str] = field(default_factory=list)
