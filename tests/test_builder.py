"""The search builder from the form to a saved search. The site is a small imitation behind the real fetcher."""
from __future__ import annotations

from importlib.resources import files

import pytest

from tests.helpers import add
from tests.shop import B
from watcher.collector.links import (
    COLOUR, CONDITION, MATERIAL, LinkError, Query, Wish, build_link, parse_link, parse_wish, read_link,
)
from watcher.collector.towns import find_towns, town_name
from watcher.config import load_settings
from watcher.notify.builder import parse_max_price
from watcher.storage import repo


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
    assert [parse_max_price(t) for t in ("50", "bis 1.200 €", " ", "80 Euro")] == [50, 1200, None, 80]
    for bad in ("abc", "-5", "20-50"):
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

async def test_from_form_to_saved_search(phone, shop, bot, db, server):
    await phone.panel("New search")
    assert phone.form["Place"] == "Köln" and phone.form["Radius"] == "10"
    await phone.fill({"What are you looking for?": "kommode", "Maximum price in €": "50"})
    for part in ("**Kommode**", "Place: Köln + 10 km", "Price: up to 50 €", "2.431 results before the price limit",
                 "• Titel <1>"):
        assert part in phone.text
    assert phone.menus == ["Category: all", "Material: any", "Colour: any", "Condition: any"] and len(shop.asked) == 1
    assert phone.buttons == ["Save", "Words, price, place", "Cancel"]

    await phone.choose("Material: any", "Holz (677)", "Eiche (49)")
    assert "2.331 results" in phone.text and len(shop.asked) == 2
    await phone.choose("Category: all", "Haus & Garten › Wohnzimmer (1.137)")
    assert len(shop.asked) == 4  # base and filtered page
    assert phone.chosen == ["Haus & Garten › Wohnzimmer (1.137)", "Material: Holz (677)", "Material: Eiche (49)"]
    await phone.press("Save")
    assert "starting now" in phone.text and bot.controls.runs == 1 and len(shop.asked) == 4 and not phone.buttons

    [s] = await repo.list_searches(db)
    link = B + "/s-koeln/sortierung:neuste/kommode/k0c88l945r10+global.material:wood,oak"
    assert (s.name, s.link, s.source_link, s.min_price_eur, s.max_price_eur) == ("Kommode", link, link, None, 50)
    assert (s.initial_lookback, s.allow_free, s.allow_vb_without_price) == (25, True, True)
    assert s.filter_summary.startswith("„kommode“")
    await server.settle()
    assert "kommode" in server.layout["Kleinanzeigen"]


async def new(phone, words="kommode", **fields):
    await phone.panel("New search")
    await phone.fill({"What are you looking for?": words} | fields)


async def test_typed_price_and_radius_win_over_the_fields(phone, shop):
    await new(phone, "kommode bis 1.200 20 km", **{"Maximum price in €": "50"})
    assert "up to 1.200 €" in phone.text and "Köln + 20 km" in phone.text


async def test_price_and_unchanged_choices_ask_for_nothing(phone, shop, db):
    await new(phone)
    assert "2.431 results\n" in phone.text
    await phone.press("Words, price, place")
    assert phone.form["What are you looking for?"] == "kommode"
    await phone.fill({"Maximum price in €": "1.200"})
    assert "up to 1.200 €" in phone.text
    await phone.choose("Category: all", "Category: all")
    await phone.press("Save")
    assert len(shop.asked) == 1 and (await repo.get_search(db, 1)).max_price_eur == 1200


async def test_removing_the_last_choice_reuses_the_page_without_any(phone, shop):
    await new(phone)
    await phone.choose("Colour: any", "Weiß (443)")
    await phone.choose("Colour: any")
    assert not phone.chosen[1:] and "2.431 results" in phone.text and len(shop.asked) == 2


async def test_places(phone, shop):
    await new(phone, Place="Berlin")
    assert "Only towns in Nordrhein-Westfalen" in phone.text and phone.buttons == ["Try again"]
    await phone.press("Try again")
    assert phone.form["What are you looking for?"] == "kommode" and phone.form["Place"] == "Berlin"
    await phone.fill({"Place": "ratingen"})
    assert "Which place" in phone.text
    await phone.choose("Place", "Ratingen (16276)")
    assert "Place: Ratingen + 10 km" in phone.text
    await phone.press("Words, price, place")
    await phone.fill({"Place": "wuppertal", "Radius": "50"})
    assert "Place: Wuppertal + 50 km" in phone.text
    await phone.press("Words, price, place")
    await phone.fill({"Place": "koeln"})
    assert [read_link(u).place for u in shop.asked] == [16276, 1561, 945]


async def test_dropped_values_after_a_category_change(phone, shop):
    shop.missing[17] = {"oak"}
    await new(phone)
    await phone.choose("Material: any", "Eiche (49)", "Holz (677)")
    await phone.choose("Category: all", "Familie, Kind & Baby (676)")
    assert "Removed" in phone.text and "Material Eiche" in phone.text and "Material: Holz (677)" in phone.chosen
    assert shop.asked[-1].endswith("k0c17l945r10+global.material:wood")


async def test_two_people_build_at_the_same_time(phone, other, shop, db):
    await new(phone)
    await new(other, "lampe")
    await phone.press("Save")
    await other.press("Save")
    assert {s.name for s in await repo.list_searches(db)} == {"Kommode", "Lampe"}


async def test_taken_names(phone, shop, db):
    for expected in ("Kommode", "Kommode Köln", "Kommode Köln 2", "Kommode Köln 3"):
        await new(phone)
        await phone.press("Save")
        assert f"**{expected}**" in phone.text
    for _ in range(3):
        await new(phone, "sehr " * 11 + "alt")
        await phone.press("Save")
    names = {s.name for s in await repo.list_searches(db)}
    assert len(names) == 7 and all(len(n) <= 40 for n in names)


async def test_block_during_a_load_keeps_the_draft(phone, shop, db):
    await new(phone)
    shop.status = 403
    await phone.choose("Colour: any", "Weiß (443)")
    assert "Not changed" in phone.text and "HTTP 403" in phone.text and len(phone.chosen) == 1
    await phone.press("Words, price, place")
    await phone.fill({"Radius": "30"})
    assert "HTTP 403" in phone.text
    await phone.press("Back")
    assert "Köln + 10 km" in phone.text
    await phone.press("Save")
    assert (await repo.get_search(db, 1)).link.endswith("l945r10")


async def test_backoff_makes_no_request(phone, shop, db):
    await repo.kv_set(db, backoff_until="2099-01-01T11:30:00.000000Z")
    await new(phone)
    assert "01.01. 12:30" in phone.text and not shop.asked


async def test_a_filter_the_site_drops_is_never_saved(phone, shop, db):
    shop.ignore = {MATERIAL}
    await new(phone)
    await phone.choose("Material: any", "Holz (677)")
    assert "did not apply: material" in phone.text
    await phone.press("Save")
    assert "material" not in (await repo.get_search(db, 1)).link


async def test_no_results_can_be_saved_and_cancel_saves_nothing(phone, shop, db):
    shop.empty = True
    await new(phone, "einhorn")
    assert "No results right now. You will hear when one appears." in phone.text and not phone.menus
    await phone.press("Cancel")
    assert "nothing was saved" in phone.text and not await repo.list_searches(db)
    await new(phone, "einhorn")
    await phone.press("Save")
    assert (await repo.get_search(db, 1)).name == "Einhorn"


async def test_a_link(phone, shop, db):
    link = B + "/s-haus-garten/koeln/preis:20:80/anbieter:privat/kommode/k0c80l945r10+global.material:oak"
    await new(phone, f"Schau mal: {link}")
    for part in ("**Kommode**", "Place: Köln + 10 km", "20 € – 80 €", "Also: anbieter:privat"):
        assert part in phone.text
    assert "Material: Eiche (49)" in phone.chosen
    await phone.press("Save")
    s = await repo.get_search(db, 1)
    assert "preis" not in s.link and "anbieter:privat" in s.link and (s.min_price_eur, s.max_price_eur) == (20, 80)
    await new(phone, "https://example.com/s-kommode/k0")
    assert "kleinanzeigen.de" in phone.text and phone.buttons == ["Try again"]


async def test_a_link_the_page_does_not_confirm_can_still_be_saved(phone, shop, db):
    shop.ignore = {MATERIAL}
    await new(phone, B + "/s-koeln/kommode/k0l945r10+global.material:oak")
    assert "can't be changed here" in phone.text and not phone.menus and phone.buttons == ["Save", "Cancel"]
    await phone.press("Save")
    assert "material:oak" in (await repo.get_search(db, 1)).link


# ---------------------------------------------------------------- changing a saved search

LINK = B + "/s-haus-garten/koeln/sortierung:neuste/anbieter:privat/kommode/k0c80l945r10+global.material:oak+x.art_s:betten"


async def open_filters(phone, db, **kw):
    s = await add(db, **{"link": LINK, "min_price_eur": 20, "max_price_eur": 50} | kw)
    async with db.tx() as conn:
        await conn.execute("UPDATE searches SET first_run_done=1")
    await phone.open(s)
    await phone.press("Filters")


async def test_edit_filters(phone, shop, db):
    await open_filters(phone, db)
    for part in ("**Kommode**", "Search words: kommode", "Price: 20 € – 50 €", "Also: anbieter:privat · x.art\\_s:betten"):
        assert part in phone.text
    assert phone.chosen == ["Haus & Garten (1.667)", "Material: Eiche (49)"]
    await phone.choose("Colour: any", "Weiß (443)")
    await phone.press("Words, price, place")
    await phone.fill({"Maximum price in €": "10"})
    assert "minimum of 20 €" in phone.text
    await phone.press("Try again")
    await phone.fill({"Maximum price in €": "60"})
    await phone.press("Save")
    assert "Saved" in phone.text and "from now on" in phone.text and "Rules" in phone.buttons
    s = await repo.get_search(db, 1)
    assert s.link == (B + "/s-koeln/sortierung:neuste/anbieter:privat/kommode/k0c80l945r10"
                          "+global.farbe:wei%C3%9F+global.material:oak+x.art_s:betten")
    assert (s.version, s.min_price_eur, s.max_price_eur, s.source_link) == (2, 20, 60, "x") and s.baseline_before
    assert await db.scalar("SELECT changed_by FROM search_versions WHERE version=2") == "edit"


async def test_edit_only_the_price_or_nothing(phone, shop, db):
    await open_filters(phone, db)
    await phone.press("Save")
    assert (await repo.get_search(db, 1)).version == 1
    await phone.press("Filters")
    await phone.press("Words, price, place")
    await phone.fill({"Maximum price in €": ""})
    await phone.press("Save")
    s = await repo.get_search(db, 1)
    assert (s.version, s.link, s.min_price_eur, s.max_price_eur, s.baseline_before) == (2, LINK, 20, None, None)


async def test_edit_keeps_a_value_without_results(phone, shop, db):
    shop.offers[MATERIAL] = [("wood", "Holz", 5)]
    await open_filters(phone, db)
    assert "Material: Oak" in phone.chosen


async def test_edit_without_place_or_words(phone, shop, db):
    link = B + "/s-haus-garten/sortierung:neuste/c80"
    await open_filters(phone, db, link=link)
    assert "all of Germany" in phone.text and "Search words" not in phone.text
    await phone.press("Words, price, place")
    assert phone.form["Radius"] == "0"
    await phone.fill({})
    await phone.press("Save")
    assert (await repo.get_search(db, 1)).link == link and "Saved" in phone.text


async def test_edit_that_cannot_load_shows_the_search_again(phone, shop, db):
    shop.status = 403
    await open_filters(phone, db)
    assert "HTTP 403" in phone.text and "Filters" in phone.buttons


async def test_someone_elses_change_is_not_overwritten(phone, other, shop, db):
    await open_filters(phone, db)
    await other.open(await repo.get_search(db, 1))
    await other.press("Filters")
    await other.choose("Colour: any", "Weiß (443)")
    await other.press("Save")
    await phone.choose("Condition: any", "Gut (490)")
    await phone.press("Save")
    assert "in the meantime" in phone.text and "zustand" not in (await repo.get_search(db, 1)).link
