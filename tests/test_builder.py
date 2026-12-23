"""The search builder from a typed message to a saved search. The site is a small imitation behind the real fetcher."""
from __future__ import annotations

import json
from dataclasses import replace
from html import escape
from importlib.resources import files

import httpx
import pytest

from tests.helpers import SETTINGS, add
from tests.test_bot import bot, phone, tg  # noqa: F401  (fixtures)
from watcher.collector.fetch import HttpFetcher, Pacer
from watcher.collector.links import (
    COLOUR, CONDITION, MATERIAL, LinkError, Query, Wish, build_link, parse_link, parse_wish, read_link,
)
from watcher.collector.towns import find_towns, town_name
from watcher.config import load_settings
from watcher.models import SearchState
from watcher.notify.builder import parse_max_price
from watcher.pipeline import Watcher
from watcher.storage import repo

B = "https://www.kleinanzeigen.de"
CATEGORIES = {80: "Haus & Garten", 88: "Wohnzimmer", 17: "Familie, Kind & Baby"}


def pack(value):
    """The way the site embeds its data."""
    if isinstance(value, list):
        return [1, [pack(v) for v in value]]
    if isinstance(value, dict):
        return [0, {k: pack(v) for k, v in value.items()}]
    return [0] if value is None else [0, value]


def island(**props) -> str:
    return f'<astro-island props="{escape(json.dumps({k: pack(v) for k, v in props.items()}), quote=True)}"></astro-island>'


class FakeShop:
    """Answers search links with a results page in the site's format."""

    def __init__(self):
        self.asked: list[str] = []
        self.offers = {
            MATERIAL: [("oak", "Eiche", 49), ("wood", "Holz", 677)] + [(f"m{n}", f"Stoff {n}", 1) for n in range(8)],
            COLOUR: [("weiß", "Weiß", 443)],
            CONDITION: [("new", "Neu", 62), ("ok", "Gut", 490)],
        }
        self.missing: dict[int, set[str]] = {}  # category -> values it does not have
        self.ignore: set[str] = set()  # attributes the site silently drops
        self.empty = False
        self.status = 200

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.asked.append(str(request.url))
        if self.status != 200:
            return httpx.Response(self.status)
        q = read_link(str(request.url))
        picks = {k: v for k, v in q.picks.items() if k not in self.ignore}
        base = build_link(replace(q, picks={}, attributes=()))
        menus = [] if self.empty else [
            {"localizedName": "?", "menuItems": [{"localizedName": "Alle", "url": base, "count": 5}] if name in picks else
             [{"key": k, "localizedName": n, "count": c, "url": f"{base}+{name}:{k}"} for k, n, c in values
              if k not in self.missing.get(q.category, ())]}
            for name, values in self.offers.items()]
        category_menu = {"menuItems": [], "hiddenMenuItems": []} if self.empty else {
            "menuItems": [{"url": "/s-x/kommode/k0c80l945r10", "count": 1667, "menuItems": [
                {"url": "/s-x/kommode/k0c88l945r10", "count": 1137}]}], "hiddenMenuItems": [{"categoryId": 17, "count": 676}]}
        tree = [{"id": 0, "categoryName": "Alle", "children": []}, {"id": 80, "categoryName": CATEGORIES[80], "children": [
            {"id": 88, "categoryName": CATEGORIES[88], "children": []}]}, {"id": 17, "categoryName": CATEGORIES[17], "children": []}]
        hidden = {"keywords": q.words.replace("-", " "), "categoryId": q.category or "", "locationId": q.place or "",
                  "radius": q.radius or "0", "posterType": "PRIVATE" if "anbieter:privat" in q.filters else "",
                  "buyNowEnabled": "false"}
        body = "".join(f'<input type="hidden" name="{k}" value="{escape(str(v))}">' for k, v in hidden.items())
        body += island(categories=tree, globalFilters={k: ",".join(v) for k, v in picks.items()})
        body += island(browseMenus={"categoryMenu": category_menu, "attributeMenus": menus})
        if self.empty:
            body += '<div id="saved-search-empty-result"></div>'
        else:
            cards = "".join(
                f'<article data-adid="{n}" data-href="/s-anzeige/x/{n}-1-1"><h3><a>Titel &lt;{n}&gt;</a></h3>'
                '<svg data-title="calendarOutline"></svg><span>Heute, 10:00</span></article>' for n in range(1, 5))
            body += f'<h1 id="srp-breadcrumb-summary">1 - 25 von {2431 - 100 * len(picks)} Ergebnissen</h1>'
            body += f'<div id="srchrslt-adtable">{cards}</div>'
        return httpx.Response(200, html=f'<head><link rel="canonical" href="{request.url}"></head>{body}')


@pytest.fixture
def shop(bot, db):  # noqa: F811
    s = FakeShop()
    pacer = Pacer(0, 0)
    bot.check = Watcher(db, SETTINGS, None, lambda: HttpFetcher(pacer, transport=httpx.MockTransport(s))).check
    return s


class Chat:
    """The phone, with every tap on the builder's one message."""

    def __init__(self, phone, bot, tg):  # noqa: F811
        self.phone, self.bot, self.tg = phone, bot, tg

    async def say(self, text: str) -> str:
        return await self.phone.say(text)

    async def tap(self, label: str) -> str | None:
        data = next(d for text, d in self.phone.buttons.items() if text.removeprefix("✅ ").startswith(label))
        return await self.raw(data)

    async def raw(self, data: str) -> str | None:
        draft = self.bot.dialogs.pending
        return await self.phone.tap(data, message_id=getattr(draft, "message_id", None))

    @property
    def text(self) -> str:
        return self.phone.last


@pytest.fixture
def chat(phone, bot, tg, shop):  # noqa: F811
    return Chat(phone, bot, tg)


# ---------------------------------------------------------------- the message

@pytest.mark.parametrize("text, wish", [
    ("kommode", Wish("kommode")),
    ("kommode bis 50", Wish("kommode", 50)),
    ("Lampe Messing bis 1.200 € 20 km", Wish("lampe messing", 1200, 20)),
    ("kommode 20km bis 50", Wish("kommode", 50, 20)),
    ("ikea regal 80", Wish("ikea regal 80")),
    ("Tisch bis 80 Euro", Wish("tisch", 80)),
    ("bis 50 kommode", Wish("bis 50 kommode")),
    ("a/b:c, preis:1:2 +x", Wish("a b c preis 1 2 x")),
    ("Gru\u0308ner Sessel 🪑", Wish("grüner sessel")),
    ("kommode bis 50 bis 60", Wish("kommode bis 50", 60)),
])
def test_message(text, wish):
    assert parse_wish(text) == wish


@pytest.mark.parametrize("text, hint", [
    ("bis 50", "What are you looking for"), ("20 km", "What are you looking for"), ("!!", "What are you looking for"),
    ("x" * 61, "too long"), ("kommode 500 km", "1 to 200"), ("kommode 0 km", "1 to 200"),
])
def test_rejected_message(text, hint):
    with pytest.raises(LinkError, match=hint):
        parse_wish(text)


def test_max_price():
    assert [parse_max_price(t) for t in ("50", "bis 1.200 €", "OFF")] == [50, 1200, None]
    for bad in ("", "abc", "-5", "20-50"):
        with pytest.raises(ValueError):
            parse_max_price(bad)


# ---------------------------------------------------------------- links

@pytest.mark.parametrize("query, link", [
    (Query("kommode", None, 945, 10, place_name="Köln"), "/s-koeln/sortierung:neuste/kommode/k0l945r10"),
    (Query("kommode", 80, 945, 10, {MATERIAL: ("wood", "oak")}, "Köln", ("anbieter:privat",)),
     "/s-koeln/sortierung:neuste/anbieter:privat/kommode/k0c80l945r10+global.material:wood,oak"),
    (Query("grüner-sessel", None, 2060, 20, {CONDITION: ("new",), COLOUR: ("weiß", "grün")}, "Mülheim (Ruhr)"),
     "/s-muelheim-ruhr/sortierung:neuste/gr%C3%BCner-sessel/k0l2060r20"
     "+global.farbe:wei%C3%9F,gr%C3%BCn+global.zustand:new"),
    (Query("", 175, attributes=("tv_video.art_s:fernseher",)), "/s-sortierung:neuste/c175+tv_video.art_s:fernseher"),
])
def test_built_link(query, link):
    assert build_link(query) == B + link
    assert parse_link(B + link).link == B + link
    assert read_link(B + link).same_results(query)


def test_reading_a_link_keeps_what_the_builder_does_not_know():
    q = read_link(B + "/s-schlafzimmer/betten/koeln/sortierung:neuste/anbieter:privat/versand:nein/kleine-kommode/"
                      "k0c81l945r12+global.color:wei%C3%9F+schlafzimmer.art_s:betten")
    assert q == Query("kleine-kommode", 81, 945, 12, {COLOUR: ("weiß",)}, "Koeln",
                      ("anbieter:privat", "versand:nein"), ("schlafzimmer.art_s:betten",))


# ---------------------------------------------------------------- towns

def test_towns():
    assert find_towns("koln")[0] == find_towns("KOELN")[0] == find_towns("köln")[0] == (945, "Köln")
    assert find_towns("wupper") == [(1561, "Wuppertal")]
    assert find_towns("ratingen") == [(1775, "Ratingen"), (16276, "Ratingen")]
    assert town_name(945) == "Köln" and town_name(0) is None
    for bad, hint in (("bad", "Many"), ("berlin", "don't know"), (" ", "Type"), ("!", "Type")):
        with pytest.raises(ValueError, match=hint):
            find_towns(bad)


def test_town_list_is_packaged():
    assert "towns_nrw.json" in (files("watcher").joinpath("..", "pyproject.toml")).read_text(encoding="utf-8")


def test_defaults_come_from_settings_and_old_files_still_load(tmp_path):
    p = tmp_path / "s.yaml"
    p.write_text("search_defaults:\n  initial_lookback: 20\n")
    d = load_settings(p).search_defaults
    assert (d.place_id, d.place_name, d.radius_km, d.initial_lookback) == (945, "Köln", 10, 20)


# ---------------------------------------------------------------- a new search

@pytest.mark.parametrize("message", ["kommode bis 50", "/add kommode bis 50"])
async def test_from_text_to_saved_search(chat, shop, bot, db, tg, message):  # noqa: F811
    await chat.say(message)
    assert tg.sent()[0]["text"] == "Checking…" and len(tg.sent("sendMessage")) == 1
    for part in ("<b>Kommode</b>", "Category: all", "Place: Köln + 10 km", "Maximum price: 50 €",
                 "Material: any · Colour: any · Condition: any", "2.431 results before the price limit", "• Titel &lt;1&gt;"):
        assert part in chat.text
    assert list(chat.phone.buttons) == ["Category", "Place", "Radius", "Price", "Material", "Colour", "Condition", "✅ Save", "Cancel"]
    assert len(shop.asked) == 1

    await chat.tap("Material")
    assert list(chat.phone.buttons)[:2] == ["Holz (677)", "Eiche (49)"] and "More (2)" in chat.phone.buttons
    await chat.tap("Eiche")
    await chat.tap("More")
    assert "Stoff 7 (1)" in chat.phone.buttons
    await chat.tap("Holz")
    assert len(shop.asked) == 1
    await chat.tap("Done")
    assert "Material: Holz, Eiche" in chat.text and "2.331 results" in chat.text and len(shop.asked) == 2
    await chat.tap("Category")
    assert list(chat.phone.buttons)[:3] == ["✅ All", "Haus & Garten (1.667)",
                                            "Haus & Garten › Wohnzimmer (1.137)"]
    await chat.tap("Haus & Garten › Wohnzimmer")
    assert "Category: Haus &amp; Garten › Wohnzimmer" in chat.text and len(shop.asked) == 4  # base and filtered page
    assert await chat.tap("Save") == "Saved" and len(shop.asked) == 4
    assert "starting now" in chat.text and bot.controls.runs == 1

    [s] = await repo.list_searches(db)
    link = B + "/s-koeln/sortierung:neuste/kommode/k0c88l945r10+global.material:wood,oak"
    assert (s.name, s.link, s.source_link, s.min_price_eur, s.max_price_eur) == ("Kommode", link, link, None, 50)
    assert (s.initial_lookback, s.allow_free, s.allow_vb_without_price) == (25, True, True)
    assert s.filter_summary.startswith("„kommode“")
    assert len(tg.sent("sendMessage")) == 1  # one message, edited throughout
    assert all(len(d.encode()) <= 64 for p in tg.sent() for row in (p.get("reply_markup") or {"inline_keyboard": []})["inline_keyboard"]
               for b in row if (d := b.get("callback_data")))


async def test_ticks_price_and_unchanged_choices_ask_for_nothing(chat, shop, db):
    await chat.say("kommode")
    assert "2.431 results\n" in chat.text
    await chat.tap("Colour")
    await chat.tap("Weiß")
    await chat.tap("Weiß")
    await chat.tap("Done")
    await chat.tap("Price")
    assert "or off" in await chat.say("viel")
    assert "Maximum price: 1.200 €" in await chat.say("1.200")
    await chat.tap("Radius")
    await chat.tap("10")
    await chat.tap("Category")
    await chat.tap("All")
    await chat.tap("Material")
    await chat.tap("Holz")
    await chat.tap("« Back")
    assert "Material: any" in chat.text
    await chat.tap("Save")
    assert len(shop.asked) == 1 and (await repo.get_search(db, 1)).max_price_eur == 1200


async def test_removing_the_last_tick_reuses_the_page_without_ticks(chat, shop):
    await chat.say("kommode")
    for _ in range(2):
        await chat.tap("Colour")
        await chat.tap("Weiß")
        await chat.tap("Done")
    assert "Colour: any" in chat.text and "2.431 results" in chat.text and len(shop.asked) == 2


async def test_place_and_radius(chat, shop, db):
    await add(db, link=B + "/s-bonn/sortierung:neuste/x/k0l1622r5", name="Other")
    await chat.say("kommode")
    await chat.tap("Place")
    assert list(chat.phone.buttons)[0] == "✅ Köln" and len(chat.phone.buttons) == 3
    assert "Only towns in Nordrhein-Westfalen" in await chat.say("Berlin")
    await chat.say("ratingen")
    assert "Ratingen (16276)" in chat.phone.buttons
    await chat.tap("Ratingen (16276)")
    assert "Place: Ratingen + 10 km" in chat.text
    await chat.tap("Place")
    await chat.say("wuppertal")
    assert "Place: Wuppertal + 10 km" in chat.text
    assert "Place: Wuppertal + 35 km" in await chat.say("35 km")
    await chat.tap("Radius")
    assert "1 to 200" in await chat.say("0")
    assert "+ 40 km" in await chat.say("40")
    assert [read_link(u).place for u in shop.asked] == [945, 16276, 1561, 1561, 1561]


async def test_dropped_values_after_a_category_change(chat, shop):
    shop.missing[17] = {"oak"}
    await chat.say("kommode")
    await chat.tap("Material")
    await chat.tap("Eiche")
    await chat.tap("Holz")
    await chat.tap("Done")
    await chat.tap("Category")
    await chat.tap("Familie")
    assert "Removed" in chat.text and "Material Eiche" in chat.text and "Material: Holz ·" in chat.text
    assert shop.asked[-1].endswith("k0c17l945r10+global.material:wood")


async def test_outdated_buttons(chat, phone, bot, shop, db):  # noqa: F811
    await chat.say("kommode")
    old = bot.dialogs.pending.message_id
    save, category = phone.buttons["✅ Save"], phone.buttons["Category"]
    await chat.tap("Category")
    assert "out of date" in await chat.raw(save)  # same message, earlier view
    assert "Pick one" in chat.text
    await chat.tap("« Back")
    save = phone.buttons["✅ Save"]
    await chat.say("lampe")  # a new text starts over
    assert "<b>Lampe</b>" in chat.text
    for data in (save, category):
        assert "out of date" in await phone.tap(data, message_id=old)
    save = phone.buttons["✅ Save"]
    assert await chat.say("/cancel") == "Cancelled."
    assert "out of date" in await phone.tap(save)
    assert not await repo.list_searches(db)


async def test_taken_names(chat, db):
    for expected in ("Kommode", "Kommode Köln", "Kommode Köln 2", "Kommode Köln 3"):
        await chat.say("kommode")
        await chat.tap("Save")
        assert f"<b>{expected}</b>" in chat.text
    for _ in range(3):
        await chat.say("sehr " * 11 + "alt")
        await chat.tap("Save")
    names = {s.name for s in await repo.list_searches(db)}
    assert len(names) == 7 and all(len(n) <= 40 for n in names)


async def test_block_during_a_load_keeps_the_card(chat, shop, db):
    await chat.say("kommode")
    shop.status = 403
    await chat.tap("Radius")
    await chat.tap("30")
    assert "Not changed" in chat.text and "HTTP 403" in chat.text and "Köln + 10 km" in chat.text
    await chat.tap("Save")
    assert (await repo.get_search(db, 1)).link.endswith("l945r10")
    await chat.say("lampe")
    assert "HTTP 403" in chat.text and not chat.phone.buttons


async def test_backoff_makes_no_request(chat, shop, db):
    await chat.say("kommode")
    await repo.kv_set(db, backoff_until="2099-01-01T11:30:00.000000Z")
    await chat.tap("Radius")
    await chat.tap("30")
    assert "01.01. 12:30" in chat.text and "Köln + 10 km" in chat.text
    await chat.say("lampe")
    assert "01.01. 12:30" in chat.text and len(shop.asked) == 1


async def test_a_filter_the_site_drops_is_never_saved(chat, shop, db):
    shop.ignore = {MATERIAL}
    await chat.say("kommode")
    await chat.tap("Material")
    await chat.tap("Holz")
    await chat.tap("Done")
    assert "did not apply: material" in chat.text and "Material: any" in chat.text
    await chat.tap("Save")
    assert "material" not in (await repo.get_search(db, 1)).link


async def test_no_results_can_be_saved(chat, shop, db):
    shop.empty = True
    await chat.say("einhorn")
    assert "No results right now. You will hear when one appears." in chat.text
    assert list(chat.phone.buttons) == ["Place", "Radius", "Price", "✅ Save", "Cancel"]
    await chat.tap("Save")
    assert (await repo.get_search(db, 1)).name == "Einhorn"


async def test_rejected_text_keeps_the_draft_and_cancel_drops_it(chat, db):
    await chat.say("kommode")
    save = chat.phone.buttons["✅ Save"]
    assert "What are you looking for" in await chat.say("bis 50")
    await chat.raw("f:999:back")
    assert "<b>Kommode</b>" in chat.text and save in chat.phone.buttons.values()
    await chat.tap("Cancel")
    assert "nothing was saved" in chat.text and not await repo.list_searches(db)


# ---------------------------------------------------------------- changing a saved search

LINK = B + "/s-haus-garten/koeln/sortierung:neuste/anbieter:privat/kommode/k0c80l945r10+global.material:oak+x.art_s:betten"


async def open_filters(chat, db, **kw):
    await add(db, **{"link": LINK, "min_price_eur": 20, "max_price_eur": 50} | kw)
    async with db.tx() as conn:
        await conn.execute("UPDATE searches SET first_run_done=1")
    await chat.phone.tap("s:1:open")
    return await chat.tap("Filters")


async def test_edit_filters(chat, shop, db):
    await open_filters(chat, db)
    for part in ("<b>Kommode</b>", "Search words: kommode", "Category: Haus &amp; Garten", "Price: 20 € – 50 €",
                 "Material: Eiche", "Also: anbieter:privat · x.art_s:betten"):
        assert part in chat.text
    await chat.tap("Colour")
    await chat.tap("Weiß")
    await chat.tap("Done")
    await chat.tap("Price")
    assert "minimum of 20 €" in await chat.say("10")
    await chat.say("60")
    assert await chat.tap("Save") == "Saved" and "from now on" in chat.text
    s = await repo.get_search(db, 1)
    assert s.link == (B + "/s-koeln/sortierung:neuste/anbieter:privat/kommode/k0c80l945r10"
                          "+global.farbe:wei%C3%9F+global.material:oak+x.art_s:betten")
    assert (s.version, s.min_price_eur, s.max_price_eur, s.source_link) == (2, 20, 60, "x") and s.baseline_before
    assert await db.scalar("SELECT changed_by FROM search_versions WHERE version=2") == "edit"


async def test_edit_only_the_price_or_nothing(chat, db):
    await open_filters(chat, db)
    await chat.tap("Save")
    assert (await repo.get_search(db, 1)).version == 1
    await chat.tap("Filters")
    await chat.tap("Price")
    await chat.say("off")
    await chat.tap("Save")
    s = await repo.get_search(db, 1)
    assert (s.version, s.link, s.min_price_eur, s.max_price_eur, s.baseline_before) == (2, LINK, 20, None, None)


async def test_edit_keeps_a_value_without_results(chat, shop, db):
    shop.offers[MATERIAL] = [("wood", "Holz", 5)]
    await open_filters(chat, db)
    assert "Material: Oak" in chat.text


async def test_edit_without_place_or_words(chat, db):
    await open_filters(chat, db, link=B + "/s-haus-garten/sortierung:neuste/c80")
    assert "Place" not in chat.text and "Search words" not in chat.text
    assert not {"Place", "Radius"} & set(chat.phone.buttons) and "Material" in chat.phone.buttons


async def test_edit_that_cannot_load_shows_the_search_again(chat, shop, db):
    shop.status = 403
    assert await open_filters(chat, db) == "Not opened"
    assert "HTTP 403" in chat.text and "Filters" in chat.phone.buttons


async def test_other_buttons_end_an_edit(chat, phone, db):  # noqa: F811
    await open_filters(chat, db)
    save = phone.buttons["✅ Save"]
    await phone.tap("s:1:pause", message_id=5)
    assert "out of date" in await phone.tap(save)
    assert (await repo.get_search(db, 1)).state is SearchState.PAUSED
    await phone.tap("s:1:filters")
    await chat.tap("Cancel")
    assert "Filters:" in chat.text and "paused" in chat.text
