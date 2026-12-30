from datetime import UTC, datetime

import pytest

from tests.fake_discord import checked, text_of
from tests.helpers import ad
from watcher.distance import step
from watcher.models import PriceType, Score, Search, SearchState
from watcher.notify import cards

NOW = datetime(2026, 12, 23, 20, 0, tzinfo=UTC)  # 21:00 in Berlin


HOME = (50.0, 7.0)
KM = 1 / 111.195  # degrees of latitude


def full(**kw):
    return ad(1, title="Kommode Eiche", price_eur=45, price_type=PriceType.VB, location_text="50823 Ehrenfeld", distance_km=6.0,
              shipping=True, commercial=True, position=(50.0 + 2 * KM, 7.0), description="Schöne  alte\nKommode, 80x40 cm",
              attributes={"Zustand": "Gut", "Material": "Holz", "Farbe": "Braun"}, photos=tuple(f"https://x/{n}.jpg" for n in range(6)), **kw)


def test_card_from_top_to_bottom():
    view = checked(cards.card_view(full(), HOME))
    parts = view.to_components()[0]["components"]
    assert [p["type"] for p in parts] == [10, 12, 12, 10, 1]
    assert parts[0]["content"] == "## 45 € VB\n**Kommode Eiche**\nEhrenfeld · 🟢 close · Versand · Händler"
    assert [len(p["items"]) for p in parts[1:3]] == [1, 3]
    assert parts[3]["content"] == "Gut · Holz · 80 × 40 cm\nSchöne alte Kommode, 80x40 cm"


def test_card_without_its_page_or_photos():
    a = ad(1, location_text="50823 Ehrenfeld", distance_km=6.5, snippet="Kurz...", thumb_url="https://x/y.jpg")
    parts = checked(cards.card_view(a, HOME)).to_components()[0]["components"]
    assert [p["type"] for p in parts] == [10, 12, 10, 1]
    assert parts[0]["content"].endswith("Ehrenfeld · 6,5 km") and parts[2]["content"] == "Kurz..."
    bare = checked(cards.card_view(ad(1), None)).to_components()[0]["components"]
    assert [p["type"] for p in bare] == [10, 1]
    assert len(checked(cards.card_view(full(), HOME, photo=False)).to_components()[0]["components"]) == 3


@pytest.mark.parametrize("km, word", [(0, "close"), (2.9, "close"), (3.1, "medium"), (6.9, "medium"), (7.1, "far")])
def test_distance_steps(km, word):
    assert step(HOME, (50.0 + km * KM, 7.0)).endswith(word)


@pytest.mark.parametrize("text, size", [
    ("Maße 80 x 40 x 90 cm", "80 × 40 × 90 cm"), ("120cm x 60cm", "120 × 60 cm"), ("80x200cm groß", "80 × 200 cm"),
    ("Breite 80 cm, Höhe: ca. 90,5 cm", "Breite 80, Höhe 90,5 cm"), ("Set 2x4 Stück, 10 cm", ""), ("1 x 2 Lampen", ""),
])
def test_size(text, size):
    assert cards.size_text(text) == size


def test_only_free_ads_have_a_green_edge():
    assert [bool(cards.card_view(ad(1, price_type=t), None).to_components()[0].get("accent_color"))
            for t in (PriceType.FREE, PriceType.VB)] == [True, False]


@pytest.mark.parametrize("price, kind, text", [
    (45, PriceType.VB, "45 € VB"), (None, PriceType.VB, "VB"), (None, PriceType.FREE, "Zu verschenken"),
    (None, PriceType.UNKNOWN, "Preis unbekannt"), (12500, PriceType.FIXED, "12.500 €"),
])
def test_price(price, kind, text):
    assert cards.price_text(ad(1, price_eur=price, price_type=kind)) == text


@pytest.mark.parametrize("filler", ["**_~`|>#", "😀", "a" * 7 + " "])
def test_ad_text_cannot_format_the_card_or_exceed_the_limit(filler):
    long = filler * 1000
    a = ad(1, title=long, location_text=long, description=long, distance_km=12.5, shipping=True, attributes={"Zustand": long})
    text = text_of(checked(cards.card_view(a, None)))
    assert len(text.split("\n")[-1].replace("\\", "")) <= 300 and "***" not in text


async def test_rating_buttons():
    view = checked(cards.card_view(ad(7), None, "pass"))
    assert view.is_finished()  # the library must not collect hundreds of these a day
    link, *ratings = view.children[0].children[-2].children
    assert link.url == ad(7).url and [b.custom_id for b in ratings] == ["fb:7:love", "fb:7:like", "fb:7:pass", "fb:7:never"]
    assert [b.style.name for b in ratings] == ["secondary", "secondary", "success", "secondary"]
    [why] = view.children[0].children[-1].children
    assert (why.custom_id, why.label) == ("why:7", "Why?")
    assert "why:" not in str(cards.card_view(ad(7), None).to_components())  # only once it is rated


def test_score_line():
    text = text_of(checked(cards.card_view(full(score=Score(8, "Solid *teak*", True)), HOME)))
    assert text.split("\n")[1:3] == ["**Kommode Eiche**", "💰 **8/10** · Solid \\*teak\\*"]
    assert "\n**0/10** · Toy" in text_of(cards.card_view(ad(1, score=Score(0, "Toy")), None))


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
