"""Hand-made pages (synthetic_*). Tests on real saved pages are in test_saved_pages.py."""
from datetime import UTC, datetime
from functools import cache
from pathlib import Path

import pytest

from watcher.collector.parse import parse_page, parse_posted
from watcher.config import BERLIN
from watcher.models import AdSummary, ParsedPage, PriceType

FIXTURES = Path(__file__).parent / "fixtures"
NOW = datetime(2026, 12, 23, 14, 23, tzinfo=BERLIN)


def html(name: str) -> str:
    return (FIXTURES / f"{name}.html").read_text(encoding="utf-8")


@cache
def page(name: str) -> ParsedPage:
    return parse_page(html(name), NOW)


def card(name: str, ad_id: str) -> AdSummary:
    return next(c for c in page(name).cards if c.ad_id == ad_id)


def berlin(*args: int) -> datetime:
    return datetime(*args, tzinfo=BERLIN)


def test_similar_ads_on_an_empty_page_are_not_results():
    parsed = page("synthetic_empty_similar")
    assert parsed.is_empty and parsed.cards == []


@pytest.mark.parametrize(("ad_id", "price", "kind"), [
    ("1001", None, PriceType.VB),
    ("1002", 1234, PriceType.FIXED),
    ("1003", None, PriceType.FREE),
    ("1004", 1150, PriceType.VB),
])
def test_synthetic_prices(ad_id, price, kind):
    ad = card("synthetic_cards", ad_id)
    assert (ad.price_eur, ad.price_type, ad.is_top) == (price, kind, False)


def test_no_picture_date_only_and_comma_distance():
    ad = card("synthetic_cards", "1005")
    assert ad.thumb_url is None
    assert (ad.posted_at, ad.posted_date_only) == (berlin(2026, 12, 20), True)
    assert ad.distance_km == 0.9


def test_wanted_badge():
    wanted = [c.ad_id for c in page("synthetic_cards").cards if c.is_wanted]
    assert wanted == ["1006"]


def test_missing_timestamp_marks_top_ad():
    top = [c.ad_id for c in page("synthetic_cards").cards if c.is_top]
    assert top == ["1007"]


def test_malformed_cards_are_counted_and_left_out():
    parsed = page("synthetic_cards")
    assert parsed.parse_errors == 3
    # 1008 has no id attribute, so its id comes from the URL
    assert [c.ad_id for c in parsed.cards] == [str(i) for i in range(1001, 1009)]


def test_blocked_page():
    parsed = page("synthetic_blocked")
    assert parsed.is_blocked and not parsed.is_empty and parsed.cards == []


def test_consent_wall():
    assert parse_page("<h1>Willkommen</h1><button>Alle akzeptieren</button>", NOW).is_blocked


@pytest.mark.parametrize("text", ["", "Morgen, 10:00", "Heute, 25:00", "31.02.2026", "seit 3 Tagen"])
def test_unknown_times(text):
    assert parse_posted(text, NOW) == (None, False)


@pytest.mark.parametrize(("now", "text", "expected"), [
    # 23:30 UTC is already the next day in Berlin
    (datetime(2026, 12, 23, 23, 30, tzinfo=UTC), "Heute, 00:10", (2026, 12, 23, 23, 10)),
    (datetime(2026, 12, 23, 23, 30, tzinfo=UTC), "Gestern, 23:59", (2026, 12, 23, 22, 59)),
    (datetime(2026, 12, 23, 22, 59, tzinfo=UTC), "Heute, 23:58", (2026, 12, 23, 22, 58)),
    (berlin(2027, 1, 1, 0, 0), "Gestern, 12:00", (2026, 12, 31, 11, 0)),
    # clocks go forward on 2026-03-29 at 02:00
    (berlin(2026, 3, 29, 12, 0), "Heute, 01:30", (2026, 3, 29, 0, 30)),
    (berlin(2026, 3, 29, 12, 0), "Heute, 03:30", (2026, 3, 29, 1, 30)),
    (berlin(2026, 3, 30, 0, 5), "Gestern, 00:30", (2026, 3, 28, 23, 30)),
    # clocks go back on 2026-10-25 at 03:00, so 02:30 happens twice
    (berlin(2026, 10, 25, 12, 0), "Heute, 01:30", (2026, 10, 24, 23, 30)),
    (berlin(2026, 10, 25, 12, 0), "Heute, 02:30", (2026, 10, 25, 1, 30)),
    (datetime(2026, 10, 25, 0, 45, tzinfo=UTC), "Heute, 02:30", (2026, 10, 25, 0, 30)),
    (berlin(2026, 10, 26, 0, 5), "Gestern, 23:30", (2026, 10, 25, 22, 30)),
])
def test_times_across_midnight_and_dst(now, text, expected):
    posted, date_only = parse_posted(text, now)
    assert posted.astimezone(UTC) == datetime(*expected, tzinfo=UTC)
    assert not date_only


@pytest.mark.parametrize(("text", "expected"), [
    ("20.12.2026", (2026, 12, 19, 23)),
    ("29.03.2026", (2026, 3, 28, 23)),  # midnight before the clocks go forward: still +01:00
    ("30.03.2026", (2026, 3, 29, 22)),
    ("25.10.2026", (2026, 10, 24, 22)),  # midnight before they go back: still +02:00
    ("26.10.2026", (2026, 10, 25, 23)),
])
def test_dates_are_berlin_midnight(text, expected):
    posted, date_only = parse_posted(text, NOW)
    assert posted.astimezone(UTC) == datetime(*expected, tzinfo=UTC)
    assert date_only
