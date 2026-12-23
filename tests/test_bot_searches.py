"""Adding and editing searches, driven through the real update handling."""
from __future__ import annotations

from dataclasses import replace

import pytest

from tests.helpers import LINK, add
from tests.test_bot import bot, phone, tg  # noqa: F401  (fixtures)
from watcher.collector.links import LinkError, extract_url, parse_link
from watcher.collector.preview import Preview
from watcher.models import SearchState
from watcher.notify.searches import parse_price, parse_radius, parse_words
from watcher.storage import repo

URL = "https://www.kleinanzeigen.de/s-koeln/preis:20:150/kommode/k0l945r10"


class FakePreview:
    def __init__(self):
        self.calls: list[str] = []
        self.error: str | None = None
        self.warnings: list[str] = []

    async def __call__(self, text: str) -> Preview:
        self.calls.append(text)
        if self.error:
            raise LinkError(self.error)
        url = extract_url(text)
        if not url:
            raise LinkError("I need a link.")
        p = parse_link(url)
        return Preview(p.link, url, p.min_price, p.max_price, f"Köln & <{p.radius_km} km>", 1075,
                       ["Alte <Kommode>", "B", "C"], self.warnings)


@pytest.fixture(autouse=True)
def preview(bot):  # noqa: F811
    bot.preview = FakePreview()
    return bot.preview


async def versions(db, search_id: int = 1) -> list[str]:
    rows = await db.all("SELECT changed_by FROM search_versions WHERE search_id=? ORDER BY version", (search_id,))
    return [r["changed_by"] for r in rows]


# ---------------------------------------------------------------- parsing

@pytest.mark.parametrize("text, result", [
    ("20-100", (20, 100)), ("-100", (None, 100)), ("20-", (20, None)), ("Off", (None, None)),
    (" 20 – 100 € ", (20, 100)), ("1.000-2.500", (1000, 2500)), ("0-0", (0, 0)),
])
def test_price_input(text, result):
    assert parse_price(text) == result


@pytest.mark.parametrize("text", ["100-20", "-", "", "100", "a-b", "20-100-300", "20.50-30", "1-99999999999"])
def test_bad_price_input(text):
    with pytest.raises(ValueError):
        parse_price(text)


def test_words_and_radius_input():
    assert parse_words(" Messing,  Art  Deco,\nmessing ") == ("messing", "Art Deco")
    assert parse_words("-") == parse_words("OFF") == ()
    for bad in (" , ", "x" * 900):
        with pytest.raises(ValueError):
            parse_words(bad)
    assert (parse_radius("15 km"), parse_radius("off")) == (15, None)
    with pytest.raises(ValueError):
        parse_radius("500")


# ---------------------------------------------------------------- adding

@pytest.mark.parametrize("start", ["/add {}", "/add\n{}", "Schau mal: {}"])
async def test_add_flow(phone, bot, db, start):  # noqa: F811
    text = await phone.say(start.format(URL))
    assert "Köln &amp; &lt;10 km&gt;" in text and "1.075" in text and "Alte &lt;Kommode&gt;" in text
    assert "20 € – 150 €" in text and "Name this search" in text
    assert "1 to 40" in await phone.say("x" * 41)
    assert "newest <b>25</b>" in await phone.say("  Kommode   <3 ")
    assert await phone.tap(phone.buttons["50"]) is None
    assert "✅ 50" in phone.buttons
    assert "from 10 to 50" in await phone.say("9")
    assert "newest <b>12</b>" in await phone.say("12")
    save = phone.buttons["Save"]
    assert await phone.tap(save) == "Saved"
    assert "starting now" in phone.last and bot.controls.runs == 1

    [s] = await repo.list_searches(db)
    assert (s.name, s.initial_lookback, s.min_price_eur, s.max_price_eur) == ("Kommode <3", 12, 20, 150)
    assert s.source_link == URL and "preis:" not in s.link and s.allow_free and s.allow_vb_without_price
    assert await versions(db) == ["add"]
    assert "out of date" in await phone.tap(save)
    assert len(await repo.list_searches(db)) == 1


async def test_add_rejects_bad_links_and_taken_names(phone, preview, db):  # noqa: F811
    await add(db)
    preview.error = "No <results>"
    assert await phone.say(URL) == "No &lt;results&gt;"
    preview.error, preview.warnings = None, ["No location"]
    assert "⚠️ No location" in await phone.say(URL)
    assert "already used" in await phone.say("Kommode")
    await phone.say("Other")
    await phone.tap(phone.buttons["Cancel"])
    assert "Cancelled" in phone.last and len(await repo.list_searches(db)) == 1


async def test_name_taken_between_naming_and_saving(phone, db):  # noqa: F811
    await phone.say(URL)
    await phone.say("Kommode")
    save = phone.buttons["Save"]
    await add(db)
    await phone.tap(save)
    assert "another name" in phone.last
    await phone.say("Kommode 2")
    await phone.tap(phone.buttons["Save"])
    assert {s.name for s in await repo.list_searches(db)} == {"Kommode", "Kommode 2"}


async def test_add_while_paused_or_running(phone, bot, db):  # noqa: F811
    await repo.kv_set(db, paused="1")
    for name, expected in (("A", "/resume"), ("B", "next one")):
        await phone.say(URL)
        await phone.say(name)
        await phone.tap(phone.buttons["Save"])
        assert expected in phone.last
        await repo.kv_set(db, paused=None)
        bot.controls.free = False
    assert bot.controls.runs == 0


async def test_commands_replace_the_step(phone, db):  # noqa: F811
    await phone.say(URL)
    await phone.say("/status")
    assert "Share a" in await phone.say("Name")
    await phone.say(URL)
    await phone.say("Name")
    save = phone.buttons["Save"]
    assert await phone.say("/cancel") == "Cancelled."
    assert await phone.say("/cancel") == "Nothing to cancel."
    assert "out of date" in await phone.tap(save)
    assert not await repo.list_searches(db)


# ---------------------------------------------------------------- list, state, archive

async def test_list_and_card(phone, db):  # noqa: F811
    assert "No searches" in await phone.say("/searches")
    await add(db, name="A & B", block_words=("<x>",))
    assert "A &amp; B · active · 0 new in 7 days" in await phone.say("/searches")
    await phone.tap(phone.buttons["Open A & B"])
    assert "Block words (title only): &lt;x&gt;" in phone.last
    assert all(len(d.encode()) <= 64 for d in phone.buttons.values())
    await phone.tap(phone.buttons["« List"])
    assert "A &amp; B" in phone.last
    assert "out of date" in await phone.tap("s:99:open")


async def test_pause_archive_restore(phone, db):  # noqa: F811
    await add(db)
    await phone.tap("s:1:open")
    assert await phone.tap(phone.buttons["⏸ Pause"]) == "Paused"
    assert (await repo.get_search(db, 1)).state is SearchState.PAUSED
    assert await phone.tap(phone.buttons["▶️ Resume"]) == "Resumed"
    old_price = phone.buttons["Price"]
    await phone.tap(phone.buttons["🗄 Archive"])
    assert (await repo.get_search(db, 1)).state is SearchState.ACTIVE  # asks first
    await phone.tap(phone.buttons["🗄 Archive"])
    assert (await repo.get_search(db, 1)).state is SearchState.ARCHIVED
    assert await versions(db) == ["add"]

    assert "Restore" in await phone.tap(old_price)
    assert "No searches" in await phone.say("/searches")
    assert "Kommode" in await phone.say("/searches archived")
    await phone.tap(phone.buttons["Open Kommode"])
    restore = phone.buttons["♻️ Restore"]
    assert await phone.tap(restore) == "Restored"
    assert "out of date" in await phone.tap(restore)
    assert (await repo.get_search(db, 1)).state is SearchState.ACTIVE
    assert await versions(db) == ["add", "restore"]


# ---------------------------------------------------------------- edits

@pytest.mark.parametrize("button, text, changed", [
    ("Price", "20-100", {"min_price_eur": 20, "max_price_eur": 100}),
    ("Block words", "a, b", {"block_words": ("a", "b")}),
    ("Required words", "messing", {"required_words": ("messing",)}),
    ("Starter batch", "30", {"initial_lookback": 30}),
    ("Rename", "Neu", {"name": "Neu"}),
])
async def test_typed_edit_writes_one_version(phone, db, button, text, changed):  # noqa: F811
    before = await add(db)
    for _ in range(2):  # the second, identical edit writes nothing
        await phone.tap("s:1:open")
        await phone.tap(phone.buttons[button])
        assert "✅ Saved" in await phone.say(text)
        assert await versions(db) == ["add", "edit"]
    assert await repo.get_search(db, 1) == replace(before, version=2, **changed)
    assert "Share a" in await phone.say("done with that step")


async def test_price_edit_explains_and_allows_retry(phone, db):  # noqa: F811
    await add(db)
    await phone.tap("s:1:price")
    assert "from now on" in phone.last
    assert "above the maximum" in await phone.say("100-20")
    assert "from now on" in await phone.say("20-")
    assert (await repo.get_search(db, 1)).min_price_eur == 20


async def test_toggles_and_batch_button(phone, db):  # noqa: F811
    await add(db)
    await phone.tap("s:1:open")
    vb = phone.buttons["VB: on"]
    await phone.tap(vb)
    await phone.tap(vb)  # double tap
    await phone.tap(phone.buttons["Free: on"])
    await phone.tap(phone.buttons["Block in snippet: off"])
    await phone.tap("s:1:batch")
    await phone.tap(phone.buttons["50"])
    s = await repo.get_search(db, 1)
    assert (s.allow_vb_without_price, s.allow_free, s.block_in_snippet, s.initial_lookback) == (False, False, True, 50)
    assert await versions(db) == ["add"] + ["edit"] * 4


async def finish_first_run(db):
    async with db.tx() as conn:
        await conn.execute("UPDATE searches SET first_run_done=1")


async def test_radius(phone, preview, db):  # noqa: F811
    await add(db)
    await finish_first_run(db)
    await phone.tap("s:1:radius")
    preview.error = "offline"
    assert await phone.tap(phone.buttons["30"]) == "Not changed"
    assert await versions(db) == ["add"]
    preview.error, preview.warnings = None, ["Large radius"]
    assert await phone.tap("s:1:setradius:30") == "Saved"
    s = await repo.get_search(db, 1)
    assert s.link.endswith("k0l945r30") and "30 km" in s.filter_summary and s.source_link == "x"
    assert s.baseline_before is not None and await versions(db) == ["add", "edit"]
    calls = len(preview.calls)
    await phone.tap("s:1:setradius:30")
    assert len(preview.calls) == calls and await versions(db) == ["add", "edit"]
    await phone.tap("s:1:radius")
    assert "Large radius" in await phone.say("80")
    assert (await repo.get_search(db, 1)).link.endswith("r80")


async def test_replace_link(phone, preview, db):  # noqa: F811
    await add(db, min_price_eur=5, max_price_eur=50)
    await finish_first_run(db)
    await phone.tap("s:1:link")
    preview.error = "No results"
    assert "Try again" in await phone.say(URL)
    preview.error = None
    new = "https://www.kleinanzeigen.de/s-koeln/schrank/k0l945r10"
    assert "limits are unchanged" in await phone.say(new)  # still the same step
    s = await repo.get_search(db, 1)
    assert s.source_link == new and s.link == LINK.format("schrank") and s.filter_summary
    assert (s.min_price_eur, s.max_price_eur) == (5, 50) and s.baseline_before

    await phone.tap("s:1:link")
    await phone.say(new.replace("schrank", "preis:20:/regal"))
    s = await repo.get_search(db, 1)
    assert (s.min_price_eur, s.max_price_eur) == (20, None)
    assert await versions(db) == ["add", "replace_link", "replace_link"]

    await phone.tap("s:1:link")
    assert "already uses" in await phone.say(s.link)
    assert len(await versions(db)) == 3


async def test_link_during_another_edit_starts_an_add(phone, db):  # noqa: F811
    await add(db)
    await phone.tap("s:1:price")
    assert "Name this search" in await phone.say(URL)


async def test_uneditable_message_gets_a_new_one(phone, tg, db):  # noqa: F811
    await add(db)
    tg.fail["editMessageText"] = [(400, "Bad Request: message is not modified"), (400, "Bad Request: message can't be edited")]
    await phone.tap("s:1:open")
    assert not tg.sent("sendMessage")
    await phone.tap("s:1:open")
    assert len(tg.sent("sendMessage")) == 1
