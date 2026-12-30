"""Tests on saved pages (kommode_*): the site's real markup, with made-up ads in it."""
from dataclasses import replace
import re

import httpx
import pytest

from tests.helpers import ad_html
from tests.test_parse import FIXTURES, NOW, berlin, card, html, page
from tests.test_service import SITE as BASE, fetcher, redirect
from watcher.collector.check import check, differences
from watcher.collector.links import COLOUR, CONDITION, MATERIAL, LinkError, page_url, parse_link, read_link
from watcher.collector.parse import parse_ad, parse_filters, parse_page
from watcher.collector.preview import preview
from watcher.models import AdPage, AdSummary, Choice, FetchResult, PageFilters, ParsedPage, PriceType

B = "https://www.kleinanzeigen.de"
SITE = f"{B}/s-anzeige/"


def photo(path: str) -> str:
    return f"https://img.kleinanzeigen.de/api/v1/prod-ads/images/{path}?rule=$_59.AUTO"


# Expected values, written without the parser. Every field is listed, defaults only where they apply.
REAL_CARDS = [
    ("kommode_plain", AdSummary(
        ad_id="3000000078", url=SITE + "schoene-beispielkommode-78/3000000078-81-964",
        title='Schöne Beispielkommode 78',
        price_eur=60, price_type=PriceType.VB, location_text="51145 Porz",
        distance_km=10, posted_at=berlin(2026, 12, 23, 14, 18),
        snippet="Erfundener Text zu Anzeige 78. Breite 80 cm, Höhe 90 cm, Tiefe 40 cm...",
        thumb_url=photo("00/00000016-0000-4000-8000-000000000016"))),
    ("kommode_plain", AdSummary(
        ad_id="3000000073", url=SITE + "kommode-beispiel-zubehoer-73/3000000073-88-983",
        title='Kommode "Beispiel" & Zubehör 73',
        price_eur=50, price_type=PriceType.FIXED, location_text="50667 Köln Altstadt",
        distance_km=0.5, posted_at=berlin(2026, 12, 23, 12, 56),
        snippet="Erfundener Text zu Anzeige 73. Breite 80 cm, Höhe 90 cm, Tiefe 40 cm...",
        thumb_url=photo("00/000000ea-0000-4000-8000-0000000000ea"), shipping=True)),
    ("kommode_plain", AdSummary(  # free
        ad_id="3000000063", url=SITE + "sideboard-beispiel-63-weiss/3000000063-20-996",
        title='Sideboard Beispiel 63, weiß',
        price_eur=None, price_type=PriceType.FREE, location_text="51063 Mülheim",
        distance_km=5, posted_at=berlin(2026, 12, 23, 10, 35),
        snippet="Erfundener Text zu Anzeige 63. Breite 80 cm, Höhe 90 cm, Tiefe 40 cm...",
        thumb_url=photo("00/00000193-0000-4000-8000-000000000193"))),
    ("kommode_plain", AdSummary(  # "ZU VERSCHENKEN" only in the title, price left empty
        ad_id="3000000067", url=SITE + "zu-verschenken-sideboard-beispiel-67-weiss/3000000067-192-18691",
        title='ZU VERSCHENKEN: Sideboard Beispiel 67, weiß',
        price_eur=None, price_type=PriceType.UNKNOWN, location_text="51069 Köln Dünnwald",
        distance_km=9, posted_at=berlin(2026, 12, 23, 11, 31),
        snippet="Erfundener Text zu Anzeige 67. Breite 80 cm, Höhe 90 cm, Tiefe 40 cm...",
        thumb_url=photo("00/00000190-0000-4000-8000-000000000190"))),
    ("kommode_price", AdSummary(  # price drop, 60 € struck through
        ad_id="3000000051", url=SITE + "sideboard-beispiel-51-weiss/3000000051-81-991",
        title='Sideboard Beispiel 51, weiß',
        price_eur=45, price_type=PriceType.VB, location_text="50739 Nippes",
        distance_km=5, posted_at=berlin(2026, 12, 22, 21, 19),
        snippet="Erfundener Text zu Anzeige 51. Breite 80 cm, Höhe 90 cm, Tiefe 40 cm...",
        thumb_url=photo("00/000000f8-0000-4000-8000-0000000000f8"))),
    ("kommode_price", AdSummary(  # "Direkt kaufen" badge
        ad_id="3000000057", url=SITE + "kommode-beispiel-zubehoer-57/3000000057-20-990",
        title='Kommode "Beispiel" & Zubehör 57',
        price_eur=30, price_type=PriceType.FIXED, location_text="50677 Köln Altstadt",
        distance_km=2, posted_at=berlin(2026, 12, 23, 2, 30),
        snippet="Erfundener Text zu Anzeige 57. Breite 80 cm, Höhe 90 cm, Tiefe 40 cm...",
        thumb_url=photo("00/000000f3-0000-4000-8000-0000000000f3"), shipping=True)),
    ("kommode_filtered", AdSummary(
        ad_id="3000000043", url=SITE + "sideboard-beispiel-43-weiss/3000000043-88-18668",
        title='Sideboard Beispiel 43, weiß',
        price_eur=100, price_type=PriceType.VB, location_text="50933 Braunsfeld",
        distance_km=5, posted_at=berlin(2026, 12, 22, 18, 39),
        snippet="Erfundener Text zu Anzeige 43. Breite 80 cm, Höhe 90 cm, Tiefe 40 cm...",
        thumb_url=photo("00/000000ff-0000-4000-8000-0000000000ff"), shipping=True)),
    ("kommode_filtered", AdSummary(
        ad_id="3000000060", url=SITE + "beispiel-kommode-60/3000000060-88-26368",
        title='Beispiel-Kommode 60',
        price_eur=100, price_type=PriceType.FIXED, location_text="50739 Longerich",
        distance_km=6, posted_at=berlin(2026, 12, 23, 9, 42),
        snippet="Erfundener Text zu Anzeige 60. Breite 80 cm, Höhe 90 cm, Tiefe 40 cm...",
        thumb_url=photo("00/000000f0-0000-4000-8000-0000000000f0"))),
]


@pytest.mark.parametrize(("name", "expected"), REAL_CARDS, ids=lambda v: getattr(v, "ad_id", v))
def test_real_card(name, expected):
    found = card(name, expected.ad_id)
    assert found.photos[0] == found.thumb_url  # the card shows them in the seller's order
    assert replace(found, photos=()) == expected


def test_photos_and_commercial_sellers():
    cards = page("kommode_plain").cards
    assert sum(c.commercial for c in cards) == 8 and max(len(c.photos) for c in cards) == 38
    assert all(c.photos and all(p.endswith("rule=$_59.AUTO") for p in c.photos) for c in cards)


def test_an_ads_own_page():
    p = parse_ad(ad_html("Kommode &amp; mehr", "Zeile 1<br>Zeile 2", {"Zustand": "Gut"}, (50.9, 7.1)))
    assert p == AdPage("Kommode & mehr", "Zeile 1 Zeile 2", {"Zustand": "Gut"}, (50.9, 7.1))
    assert parse_ad(ad_html("x", position=None)).position is None
    assert parse_ad("<title>Error</title>An error occurred") == AdPage()
    assert parse_ad("<title>x</title><div id='captcha-box'></div>").is_blocked


@pytest.mark.parametrize(("name", "cards", "total", "chips"), [
    ("kommode_plain", 27, 2440, ["Köln", "Umkreis 10 km"]),
    ("kommode_price", 25, 1127, ["Köln", "Umkreis 10 km", "20–100 €"]),
    ("kommode_filtered", 25, 1093, ["Privat", "Angebote", "Köln", "Umkreis 10 km", "20–100 €"]),
])
def test_real_page(name, cards, total, chips):
    parsed = page(name)
    assert (len(parsed.cards), parsed.parse_errors) == (cards, 0)
    assert (parsed.total_count, parsed.chips) == (total, chips)
    assert not parsed.is_empty and not parsed.is_blocked
    assert not any(c.is_wanted for c in parsed.cards)


def test_real_top_ads():
    top = [c for c in page("kommode_plain").cards if c.is_top]
    assert [c.ad_id for c in top] == ["3000000003", "3000000002"]
    assert all(c.posted_at is None for c in top)
    assert (top[0].price_eur, top[0].price_type) == (None, PriceType.VB)
    assert (top[0].location_text, top[0].distance_km) == ("45276 Steele + 200 km", 10)


def test_embedded_flag_marks_top_ad_that_shows_a_time():
    flag = "topAd&quot;:[0,false]"
    changed = html("kommode_price").replace(flag, flag.replace("false", "true"), 1)
    top = [c for c in parse_page(changed, NOW).cards if c.is_top]
    assert [c.ad_id for c in top] == ["3000000078"]
    assert top[0].posted_at


def test_bumped_old_ad_keeps_its_new_time():
    cards = page("kommode_plain").cards
    index = next(i for i, c in enumerate(cards) if c.ad_id == "3000000005")
    before, bumped, after = cards[index - 1 : index + 2]
    assert int(bumped.ad_id) < min(int(before.ad_id), int(after.ad_id))
    assert before.posted_at > bumped.posted_at > after.posted_at


def test_empty_page():
    assert page("kommode_empty") == ParsedPage(
        total_count=0, chips=["Köln", "Umkreis 10 km"], is_empty=True)


def test_consent_scripts_alone_are_not_a_block():
    no_marker = html("kommode_empty").replace("saved-search-empty-result", "renamed")
    parsed = parse_page(no_marker, NOW)
    assert not parsed.is_blocked and not parsed.is_empty


def test_page_url_matches_site_pagination():
    base = f"{B}/s-koeln/sortierung:neuste/kommode/k0l945r10"
    html = (FIXTURES / "kommode_plain.html").read_text(encoding="utf-8")
    assert f'href="{page_url(base, 2).removeprefix(B)}"' in html


def test_every_search_link_on_saved_pages_parses():
    hrefs = set()
    for page in FIXTURES.glob("*.html"):
        hrefs |= set(re.findall(r'href="(/s-[^"]+)"', page.read_text(encoding="utf-8")))
    searches = [h for h in hrefs if not h.startswith("/s-anzeige/") and ".html" not in h]
    assert len(searches) > 100
    for href in searches:
        link = parse_link(B + href).link
        assert link.count("sortierung:") == 1 and "preis:" not in link and "seite:" not in link
        assert parse_link(link).link == link
        assert link.rsplit("/", 1)[1] == href.rsplit("/", 1)[1]


async def test_preview_on_saved_pages(fixtures):
    page, empty = (fixtures / "kommode_plain.html").read_text("utf-8"), (fixtures / "kommode_empty.html").read_text("utf-8")

    def handler(req):
        if req.url.path == "/short":
            return redirect("/s-koeln/preis:20:100/kommode/k0l945r10")
        return httpx.Response(200, html=empty if "nichts" in req.url.path else page)
    async with fetcher(handler) as f:
        v = await preview(f, f"Schau mal: {BASE}/short")
        assert (v.min_price, v.max_price, len(v.sample_titles)) == (20, 100, 3)
        assert v.filter_summary.startswith("„kommode“ · Köln")
        assert "preis:" not in v.link and "sortierung:neuste" in v.link and v.total > 25
        for bad in ("hallo", "https://example.com/s-kommode/k0", f"{BASE}/s-anzeige/x/1-2-3",
                    f"{BASE}/m-suche-verwenden.html?id=1", f"{BASE}/s-koeln/nichts/k0l945r10"):
            with pytest.raises(LinkError):
                await preview(f, bad)


# ---------------------------------------------------------------- the search builder

def filters(name: str) -> PageFilters:
    return parse_filters(html(name))


def test_offers_on_the_plain_page():
    f = filters("kommode_plain")
    assert [(c.key, c.name, c.count) for c in f.categories[:3]] == [
        ("80", "Haus & Garten", 1667), ("88", "Haus & Garten › Wohnzimmer", 1137), ("17", "Familie, Kind & Baby", 676)]
    assert Choice("185", "Freizeit, Hobby & Nachbarschaft", 77) in f.categories  # the page itself has only its number
    assert {name: choices[0] for name, choices in f.attributes.items()} == {
        COLOUR: Choice("weiß", "Weiß", 793), MATERIAL: Choice("wood", "Holz", 772), CONDITION: Choice("like_new", "Sehr Gut", 942)}
    assert (f.words, f.category, f.place, f.radius, f.picks) == ("kommode", None, 945, 10, {})
    assert "Dekoration" in f.category_names[246]


def test_a_filtered_menu_offers_nothing():
    f = filters("kommode_material")
    assert MATERIAL not in f.attributes and f.attributes[COLOUR] and f.picks == {MATERIAL: {"wood"}}


@pytest.mark.parametrize("name, link, wrong", [
    ("kommode_plain", "/s-koeln/kommode/k0l945r10", []),
    ("kommode_plain", "/s-koeln/kommode-ikea/k0c80l1561r20", ["the search words", "the category", "the place", "the radius"]),
    ("kommode_stacked", "/s-koeln/anbieter:privat/versand:nein/kommode/"
                        "k0c81l945r12+global.farbe:wei%C3%9F+global.material:wood+global.zustand:like_new", []),
    ("kommode_stacked", "/s-koeln/paketdienst:dhl/kommode/k0c81l945r12+global.farbe:wei%C3%9F,rot+global.zustand:like_new",
     ["colour", "material", "paketdienst:dhl"]),
    ("kommode_dropped_filter", "/s-koeln/kommode/k0c80l945r10+tv_video.art_s:fernseher", ["tv_video.art_s:fernseher"]),
    ("kommode_bad_value", "/s-koeln/kommode/k0c80l945r10+global.material:quatsch", []),
])
def test_differences_between_asked_and_applied(name, link, wrong):
    assert differences(read_link("https://www.kleinanzeigen.de" + link), filters(name)) == wrong


@pytest.mark.parametrize("name, link", [
    ("kommode_bad_value", "/s-koeln/kommode/k0c80l945r10+global.material:quatsch"),
    ("kommode_empty", "/s-koeln/kommodexqzwvutplk/k0l945r10"),
])
async def test_builder_accepts_no_results(name, link):
    class Fetcher:
        async def get(self, url):
            return FetchResult(200, html(name), url)
    page = await check(Fetcher(), read_link("https://www.kleinanzeigen.de" + link))
    assert (page.total, page.sample_titles) == (0, [])
