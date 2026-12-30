from datetime import UTC, datetime

import pytest

from tests.fake_discord import checked, text_of
from tests.helpers import ad
from watcher.models import PriceType, Search, SearchState
from watcher.notify import cards

NOW = datetime(2026, 12, 23, 20, 0, tzinfo=UTC)  # 21:00 in Berlin


def test_card_text():
    a = ad(1, title="Messing Stehlampe 70er, Opalglas", price_eur=45, price_type=PriceType.VB,
           location_text="Ehrenfeld", distance_km=6.0, shipping=True, snippet="Schöne  alte\nStehlampe",
           posted_at=datetime(2026, 12, 23, 16, 42, tzinfo=UTC))
    assert cards.card_text("Lamps", a, NOW) == (
        "🔎 Lamps\n**Messing Stehlampe 70er, Opalglas**\n"
        "45 € VB · Ehrenfeld (6 km) · Heute 17:42 · Versand möglich\nSnippet: Schöne alte Stehlampe")
    assert cards.card_text("X", ad(1, posted_at=None), NOW) == "🔎 X\n**Kommode 1**\n50 €"


@pytest.mark.parametrize("price, kind, text", [
    (45, PriceType.VB, "45 € VB"), (None, PriceType.VB, "VB"), (None, PriceType.FREE, "Zu verschenken"),
    (None, PriceType.UNKNOWN, "Preis unbekannt"), (12500, PriceType.FIXED, "12.500 €"),
])
def test_price(price, kind, text):
    assert cards.price_text(ad(1, price_eur=price, price_type=kind)) == text


@pytest.mark.parametrize("when, date_only, text", [
    (datetime(2026, 12, 22, 23, 30, tzinfo=UTC), False, "Heute 00:30"),  # already today in Berlin
    (datetime(2026, 12, 22, 16, 42, tzinfo=UTC), False, "Gestern 17:42"),
    (datetime(2026, 12, 20, 23, 0, tzinfo=UTC), True, "21.12."),
    (datetime(2026, 12, 22, 23, 0, tzinfo=UTC), True, "Heute"),
])
def test_date(when, date_only, text):
    assert cards.date_text(when, NOW, date_only=date_only) == text


@pytest.mark.parametrize("filler", ["**_~`|>#", "😀", "a" * 7 + " "])
def test_ad_text_cannot_format_the_card_or_exceed_the_limit(filler):
    long = filler * 1000
    a = ad(1, title=long, location_text=long, snippet=long, distance_km=12.5, shipping=True, posted_at=NOW, thumb_url="https://x/y.jpg")
    text = text_of(checked(cards.card_view(long, a, NOW)))
    assert len(text.replace("\\", "").split("Snippet: ")[1]) <= 160
    assert "***" not in text


@pytest.mark.parametrize("large, kind", [(False, 11), (True, 12)])
async def test_card_with_photo_and_rating(large, kind):
    view = checked(cards.card_view("X", ad(7, thumb_url="https://x/y.jpg"), NOW, "down", large=large))
    assert f"'type': {kind}" in str(view.to_components()) and "https://x/y.jpg" in str(view.to_components())
    assert view.is_finished()  # the library must not collect hundreds of these a day
    link, up, down = view.children[0].children[-1].children
    assert (link.url, up.custom_id, down.custom_id) == (ad(7).url, "fb:7:up", "fb:7:down")
    assert (up.style.name, down.style.name) == ("secondary", "success")


def test_status():
    run = {"started_at": "2026-12-23T16:40:00.000000Z", "finished_at": "2026-12-23T16:42:00.000000Z",
           "outcome": "error", "error": "*boom*"}
    counts = {"new": 9, "passed": 3, "sent": 2}
    text = cards.status_text(run, counts, paused=True, backoff_until=datetime(2026, 12, 23, 21, tzinfo=UTC), now=NOW)
    assert "Paused" in text and "<t:1798044120:R>, error" in text and "\\*boom\\*" in text
    assert "blocked the watcher. Next try <t:" in text and "9 new · 3 passed the rules · 2 sent" in text
    idle = cards.status_text(None, counts, paused=False, backoff_until=datetime(2026, 12, 23, 19, tzinfo=UTC), now=NOW)
    assert "none yet" in idle and "blocked" not in idle


@pytest.mark.parametrize("count", [0, 1, 26, 90])
def test_every_search_can_be_opened_from_the_panel(count):
    searches = [(Search(n, f"S{n} " + "x" * 34, SearchState.ARCHIVED if n % 9 == 0 else SearchState.ACTIVE, "l", "l",
                        channel_id=10 ** 18), 9999) for n in range(count)]
    view = checked(cards.panel_view("status", searches, paused=False, nonce="n"))
    listed = [o["value"] for row in view.to_components()[0]["components"] if row["type"] == 1
              for c in row["components"] if c["type"] == 3 for o in c["options"]]
    assert sorted(map(int, listed)) == list(range(count))
