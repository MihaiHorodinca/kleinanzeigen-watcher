"""The bot in its server: channels, sending, ratings, the control panel and the connection."""
import asyncio
import logging

import discord
import pytest

from tests.fake_discord import SERVER, Tap, http_error
from tests.helpers import SETTINGS, ad, add
from watcher.config import Scoring
from watcher.models import MatchStatus, Score, SearchState
from watcher.notify import bot as bot_module
from watcher.notify.base import SendError
from watcher.notify.bot import DiscordBot, channel_name
from watcher.storage import repo


async def sent_ad(db, bot, server, n=1, **kw):
    """An ad with its card in the channel."""
    s = await add(db)
    async with db.tx() as conn:
        await repo.upsert_ad(conn, ad(n, **kw), repo.now_utc())
        await repo.insert_match(conn, str(n), s, MatchStatus.QUEUED, repo.now_utc())
        await repo.queue_match(conn, str(n), s.id, None, "regular", repo.now_utc())
    await bot.send_card(s.id, ad(n, **kw))
    return server.channel("kommode").messages[-1]


# ---------------------------------------------------------------- channels

async def test_first_start_creates_the_channels_once(bot, server, db):
    await add(db)
    s = await add(db, "Alte Lampen & Co.")
    await repo.set_state(db, (await add(db, "old")).id, SearchState.ARCHIVED)
    await repo.set_state(db, s.id, SearchState.PAUSED)
    for _ in range(2):  # a reconnect
        await bot.on_ready()
    assert server.layout == {"Kleinanzeigen": ["alte-lampen-co", "kommode", "control"]}
    assert len(server.channel("control").messages) == 1 and server.panel.pinned


async def test_a_deleted_channel_comes_back(phone, bot, server, db):
    s = await add(db)
    await bot.send_text(s.id, "a")
    del server.channels[server.channel("kommode").id]
    await bot.send_text(s.id, "b")
    assert [m.text for m in server.channel("kommode").messages] == ["b"]


async def test_two_messages_at_once_create_one_channel(phone, bot, server, db):
    s = await add(db)
    await asyncio.gather(*(bot.send_text(s.id, t) for t in "abc"))
    assert len(server.channel("kommode").messages) == 3


def test_channel_name():
    assert [channel_name(n) for n in ("Kommode Köln 2", "TV  (55\")", "🛋", "a_b")] == ["kommode-köln-2", "tv-55", "search", "a_b"]


# ---------------------------------------------------------------- sending

async def test_cards_and_texts_go_to_their_channels(phone, bot, server, db):
    s = await add(db)
    message_id = await bot.send_card(s.id, ad(1, title="Alte *Kommode*"))
    [m] = server.channel("kommode").messages
    assert m.id == message_id and "Alte \\*Kommode\\*" in m.text
    await bot.send_text(None, "⚠️ watch out")
    assert server.channel("control").messages[-1].text == "⚠️ watch out"


async def test_bad_photo_falls_back_to_text(phone, bot, server, db):
    s = await add(db)
    server.fail = lambda view: http_error(400) if view and "jpg" in str(view.to_components()) else None
    await bot.send_card(s.id, ad(1, thumb_url="https://x/y.jpg"))
    assert "Kommode 1" in server.channel("kommode").messages[0].text
    server.fail = http_error(400)
    with pytest.raises(SendError) as e:
        await bot.send_card(s.id, ad(1, thumb_url="https://x/y.jpg"))
    assert e.value.counts


@pytest.mark.parametrize("error, counts", [
    (http_error(400), True), (http_error(403), False), (http_error(404), False), (http_error(503), False),
    (OSError("offline"), False), (asyncio.TimeoutError(), False),
])
async def test_send_errors(phone, bot, server, db, error, counts):
    s = await add(db)
    await bot.send_text(s.id, "creates the channel")
    server.fail = error
    with pytest.raises(SendError) as e:
        await bot.send_text(s.id, "x")
    assert e.value.counts is counts


async def test_without_a_connection_messages_wait(bot, server, db, monkeypatch):
    monkeypatch.setattr(bot_module, "READY_SECONDS", 0.01)
    s = await add(db)
    with pytest.raises(SendError) as e:
        await bot.send_text(s.id, "x")
    assert not e.value.counts and not server.channels
    await bot.refresh()  # must not raise


# ---------------------------------------------------------------- ratings

async def test_ratings_are_shared_and_remember_who_tapped(phone, other, bot, server, db):
    card = await sent_ad(db, bot, server, thumb_url="https://x/y.jpg")
    await phone.tap(card, "fb:1:up")
    await other.tap(card, "fb:1:down")
    rows = await db.all("SELECT ad_id, rating, user_id FROM feedback ORDER BY id")
    assert [tuple(r) for r in rows] == [("1", "like", 1), ("1", "pass", 2)]  # the IDs on cards from before
    await phone.tap(card, "fb:1:love")
    styles = [b.style.name for b in card.view.children[0].children[-2].children[1:]]
    assert styles == ["success", "secondary", "secondary", "secondary"] and "Kommode 1" in card.text


async def test_a_reason_belongs_to_the_rating_it_was_given_for(phone, other, bot, server, db):
    card = await sent_ad(db, bot, server)
    await phone.tap(card, "fb:1:like")
    assert not phone.text and phone.modal is None  # nothing opens by itself
    await phone.tap(card, "why:1")
    await phone.fill({"Because of": {"style", "price"}, "In your own words": " too dear "})
    rating, reasons, note = await repo.last_feedback(db, "1")
    assert (rating, set(reasons), note) == ("like", {"style", "price"}, "too dear")
    assert "Why? ✓" in str(card.view.to_components()) and not phone.text
    await other.tap(card, "why:1")
    assert other.form == {"Because of": {"style", "price"}, "In your own words": "too dear"}
    await phone.tap(card, "fb:1:never")
    assert await repo.last_feedback(db, "1") == ("never", (), "") and "✓" not in str(card.view.to_components())


async def test_a_rated_card_keeps_its_score(phone, bot, server, db):
    card = await sent_ad(db, bot, server)
    await repo.save_score(db, "1", 1, Score(7, "Nice"), "m", 1, 1)
    await phone.tap(card, "fb:1:like")
    assert "**7/10** · Nice" in card.text


@pytest.mark.parametrize("below, score, silent", [
    (0, Score(0, "x"), False), (3, Score(2, "x"), True), (3, Score(3, "x"), False), (3, Score(1, "x", True), False), (3, None, False)])
async def test_only_low_scores_are_silent(phone, bot, server, db, below, score, silent):
    bot.settings = SETTINGS.model_copy(update={"scoring": Scoring(silent_below=below)})
    s = await add(db)
    await bot.send_card(s.id, ad(1, score=score))
    assert server.channel("kommode").messages[-1].silent is silent


async def test_taste_and_wishes(phone, bot, server, db):
    s = await add(db)
    await phone.panel("Taste")
    await phone.fill({"What the AI should know": " We like oak. "})
    assert await repo.kv_get(db, "taste") == "We like oak." and "Saved" in phone.text
    await phone.panel("Taste")
    assert phone.form == {"What the AI should know": "We like oak."}
    await phone.fill({"What the AI should know": ""})
    assert await repo.kv_get(db, "taste") is None
    await phone.open(s)
    await phone.press("Wishes")
    await phone.fill({"Wishes": "at most 80 cm"})
    s = await repo.get_search(db, s.id)
    assert (s.wishes, s.version) == ("at most 80 cm", 1) and "Wishes: at most 80 cm" in phone.text


async def test_rating_a_card_whose_photo_is_rejected(phone, bot, server, db):
    card = await sent_ad(db, bot, server, thumb_url="https://x/y.jpg")
    server.fail = lambda view: http_error(400) if view and "jpg" in str(view.to_components()) else None
    await phone.tap(card, "fb:1:up")
    assert await db.scalar("SELECT COUNT(*) FROM feedback") == 1 and "jpg" not in str(card.view.to_components())


async def test_unknown_ad(phone, bot, server, db):
    card = await sent_ad(db, bot, server)
    await phone.tap(card, "fb:999:up")
    assert "no longer stored" in phone.text and not await db.scalar("SELECT COUNT(*) FROM feedback")


async def test_taps_elsewhere_are_ignored(phone, bot, server, db):
    card = await sent_ad(db, bot, server)
    i = Tap(phone, card, {"custom_id": "fb:1:up"})
    i.guild_id = SERVER + 1
    await bot.on_interaction(i)
    assert not i.done and not await db.scalar("SELECT COUNT(*) FROM feedback")


# ---------------------------------------------------------------- the control panel

async def test_panel_shows_searches_and_state(phone, bot, server, db):
    s = await add(db)
    await phone.open(s)
    assert f"<#{(await repo.get_search(db, s.id)).channel_id}>" in server.panel.text or "Kommode" in server.panel.text
    assert "Running" in server.panel.text and "**Kommode**" in phone.text
    await phone.panel("Pause")
    assert "Paused" in phone.text and "Paused" in server.panel.text and await bot.is_paused()
    await phone.panel("Check now")
    assert "press resume" in phone.text.lower() and bot.controls.runs == 0
    await phone.panel("Resume")
    assert "Running" in server.panel.text and bot.controls.runs == 1
    bot.controls.busy = True
    await phone.panel("Check now")
    assert "already going" in phone.text


async def test_the_same_search_can_be_opened_twice(phone, server, db):
    """Discord reports a dropdown choice only if it changes, so the dropdown must be a new one each time."""
    s = await add(db)
    await phone.open(s)
    before = str(server.panel.view.to_components())
    await phone.open(s)
    assert str(server.panel.view.to_components()) != before


async def test_a_deleted_panel_comes_back(phone, bot, server):
    server.channel("control").messages.clear()
    await bot.refresh()
    assert "Running" in server.panel.text


async def test_a_crash_is_reported_to_the_person(phone, bot, caplog):
    async def boom():
        raise RuntimeError("boom")
    bot.controls.run_now = boom
    await phone.panel("Check now")
    assert "went wrong" in phone.text and "boom" in caplog.text


# ---------------------------------------------------------------- one search

async def test_pause_archive_restore(phone, bot, server, db):
    s = await add(db)
    await bot.send_text(s.id, "x")
    await phone.open(s)
    await phone.press("Pause")
    assert "paused" in phone.text and (await repo.get_search(db, 1)).state is SearchState.PAUSED
    await phone.press("Resume")
    await phone.press("Archive")
    assert (await repo.get_search(db, 1)).state is SearchState.ACTIVE  # asks first
    await phone.press("Back")
    await phone.press("Archive")
    await phone.press("Archive")
    await server.settle()
    assert phone.buttons == ["Restore"] and server.layout["Archive"] == ["kommode"]
    assert len(server.channel("kommode").messages) == 1
    await phone.press("Restore")
    await server.settle()
    s = await repo.get_search(db, 1)
    assert (s.state, s.version) == (SearchState.ACTIVE, 2) and server.layout["Archive"] == []


async def test_rules(phone, bot, server, db):
    s = await add(db, max_price_eur=80, block_words=("ikea",))
    await bot.send_text(s.id, "x")
    await phone.open(s)
    await phone.press("Rules")
    assert phone.form == {"Name": "Kommode", "Price in €": "-80", "Block words": "ikea", "Required words": "",
                          "Also": {"allow_vb_without_price", "allow_free"}}
    await phone.fill({"Name": "Alte Kommode", "Price in €": "1.000-20"})
    assert "above the maximum" in phone.text and (await repo.get_search(db, 1)).version == 1
    await phone.press("Try again")
    assert phone.form["Name"] == "Alte Kommode"
    await phone.fill({"Price in €": "20 – 1.000 €", "Block words": "Ikea, defekt\nikea", "Required words": "Holz",
                      "Also": {"block_in_snippet"}})
    s = await repo.get_search(db, 1)
    assert (s.name, s.min_price_eur, s.max_price_eur, s.version) == ("Alte Kommode", 20, 1000, 2)
    assert (s.block_words, s.required_words) == (("ikea", "defekt"), ("Holz",))
    assert (s.allow_vb_without_price, s.allow_free, s.block_in_snippet) == (False, False, True)
    await server.settle()
    assert "alte-kommode" in server.layout["Kleinanzeigen"]


async def test_unchanged_rules_write_no_version_and_names_stay_unique(phone, db):
    await add(db, "other")
    s = await add(db)
    await phone.open(s)
    await phone.press("Rules")
    await phone.fill({})
    assert "Saved" in phone.text and (await repo.get_search(db, s.id)).version == 1
    await phone.press("Rules")
    await phone.fill({"Name": "Other"})
    assert "already used" in phone.text


async def test_someone_else_archived_it(phone, other, db):
    s = await add(db)
    await phone.open(s)
    await other.open(s)
    await other.press("Archive")
    await other.press("Archive")
    await phone.press("Pause")
    assert "in the meantime" in phone.text and (await repo.get_search(db, 1)).state is SearchState.ARCHIVED


async def test_a_failing_rename_is_only_logged(phone, bot, server, db, caplog):
    s = await add(db)
    await bot.send_text(s.id, "x")
    await repo.update_criteria(db, s.id, name="New")
    server.fail = http_error(403)
    bot.place_channel(s.id)
    await server.settle()
    assert "could not rename" in caplog.text


# ---------------------------------------------------------------- the connection

async def test_start_and_stop(bot, server):
    await bot.start()
    await asyncio.wait_for(bot._ready.wait(), 1)
    assert server.panel
    await bot.stop()
    assert bot._connection.done()


async def test_unreachable_at_startup_retries(bot, server, monkeypatch):
    monkeypatch.setattr(bot_module, "RETRY_SECONDS", (0.01,))
    server.login_errors = [OSError("offline"), http_error(503), OSError("offline")]
    await bot.start()
    await asyncio.wait_for(bot._ready.wait(), 1)
    assert not server.login_errors
    await bot.stop()


async def test_the_library_does_not_refuse_requests_with_a_daily_limit(db):
    bot = DiscordBot("a.b.c", SERVER, db, SETTINGS, None, None)
    assert bot.client.http.max_ratelimit_timeout is None


async def test_bad_token_stops_the_start(bot, server):
    server.login_errors = [discord.LoginFailure("Improper token")]
    with pytest.raises(discord.LoginFailure):
        await bot.start()


async def test_not_invited_yet(bot, server, db, caplog):
    server.joined = False
    await bot.on_ready()
    assert "not in the server" in caplog.text and not bot._ready.is_set()
    server.joined = True
    await bot.on_guild_join(server)
    assert bot._ready.is_set() and server.panel


async def test_missing_permissions_are_logged_and_messages_wait(bot, server, db, caplog):
    s = await add(db)
    server.fail = http_error(403, "Missing Permissions")
    with caplog.at_level(logging.WARNING):
        await bot.on_ready()
    assert "Missing Permissions" in caplog.text
    with pytest.raises(SendError) as e:
        await bot.send_text(s.id, "x")
    assert not e.value.counts
    server.fail = None
    await bot.send_text(s.id, "x")
