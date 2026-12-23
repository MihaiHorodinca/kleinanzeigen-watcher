"""The bot in a group, where people also talk to each other."""
import logging

import httpx
import pytest
from telegram import Update

from tests.helpers import SETTINGS, add
from tests.test_bot import TOKEN, FakeControls, FakeTelegram, no_preview, store_ad
from tests.test_builder import FakeShop
from watcher.collector.fetch import HttpFetcher, Pacer
from watcher.collector.preview import Preview
from watcher.config import ConfigError, load_secrets
from watcher.notify import bot as bot_module
from watcher.notify.bot import TelegramBot
from watcher.notify.sender import flush
from watcher.pipeline import Watcher
from watcher.storage import repo

GROUP, NEW_GROUP = -500, -100500
ANNA, BEN, BOT = 11, 22, 1
SITE = "https://www.kleinanzeigen.de"
LINK = f"{SITE}/s-koeln/sortierung:neuste/kommode/k0l945r10"
MOVED = (400, "Bad Request: group chat was upgraded to a supergroup chat", {"migrate_to_chat_id": NEW_GROUP})


class Group:
    def __init__(self, bot, tg):
        self.bot, self.tg, self.n = bot, tg, 0

    async def update(self, **data):
        """Returns the texts the bot sent because of it."""
        self.n += 1
        before = len(self.tg.sent())
        await self.bot.app.process_update(Update.de_json({"update_id": self.n, **data}, self.bot.app.bot))
        return [p.get("text") or p.get("caption") for p in self.tg.sent()[before:]]

    def message(self, user, chat=GROUP, **extra):
        return {"message_id": 1000 + self.n, "date": 1, "chat": {"id": chat, "type": "supergroup", "title": "G"},
                "from": {"id": user, "is_bot": user == BOT, "first_name": "X"}, **extra}

    async def say(self, user, text, *, to=None, chat=GROUP):
        extra = {"text": text}
        if text.startswith("/"):
            extra["entities"] = [{"type": "bot_command", "offset": 0, "length": len(text.split()[0])}]
        if to:
            extra["reply_to_message"] = to
        return await self.update(message=self.message(user, chat, **extra))

    async def tap(self, user, data, message_id=None):
        return await self.update(callback_query={
            "id": "q", "from": {"id": user, "is_bot": False, "first_name": "X"}, "chat_instance": "c", "data": data,
            "message": {**self.message(BOT, text="x"), "message_id": message_id or self.tg.next_id}})

    @property
    def question(self):
        return self.message(BOT, text="a question")

    @property
    def card(self):
        return self.message(BOT, text="an ad", reply_markup={"inline_keyboard": [
            [{"text": "Open", "url": LINK}], [{"text": "👍", "callback_data": "fb:1:up"}]]})


def make_bot(db, tg, preview=no_preview):
    b = TelegramBot(TOKEN, GROUP, db, SETTINGS, preview, min_interval=0, request=tg)
    b.controls = FakeControls(db)
    return b


@pytest.fixture
def tg():
    return FakeTelegram()


@pytest.fixture
async def group(db, tg):
    b = make_bot(db, tg)
    b.shop = FakeShop()
    b.previews = []

    async def preview(text):
        b.previews.append(text)
        return Preview(link=LINK, source_link=LINK, filter_summary="kommode", min_price=None, max_price=None,
                       total=5, sample_titles=[], warnings=[])
    b.preview = preview
    b.check = Watcher(db, SETTINGS, None, lambda: HttpFetcher(
        Pacer(0, 0), transport=httpx.MockTransport(b.shop))).check
    await b.app.initialize()
    yield Group(b, tg)
    await b.stop()


# ---------------------------------------------------------------- conversation

@pytest.mark.parametrize("text", [
    "looks nice, shall we?", "kommode bis 50", "50", "20 km", "off",
    f"what about this? {SITE}/s-anzeige/kommode/3000000001-88-945", "https://example.com/kommode",
])
async def test_conversation_is_left_alone(group, text):
    assert await group.say(ANNA, text) == []
    assert await group.say(ANNA, text, to=group.card) == []
    assert await group.say(ANNA, text, to=group.question) == []  # nothing is being asked
    assert await group.say(ANNA, text, to=group.message(BEN, text="hi")) == []
    assert not group.bot.shop.asked and not group.bot.previews and group.bot.dialogs.pending is None


async def test_conversation_is_left_alone_while_a_new_search_is_open(group):
    assert "Kommode" in (await group.say(ANNA, "/add kommode bis 50"))[-1]
    asked = len(group.bot.shop.asked)
    for user in (ANNA, BEN):
        assert await group.say(user, "sofa bis 80") == []
    assert len(group.bot.shop.asked) == asked
    assert (await group.say(BEN, "/searches"))[0].startswith("No searches yet. Add one like this: /add")


# ---------------------------------------------------------------- meant for the bot

@pytest.mark.parametrize("command", ["/add kommode bis 50", "/add@w_bot kommode bis 50"])
async def test_add_command(group, command):
    assert (await group.say(ANNA, command))[-1] and group.bot.shop.asked


async def test_commands_for_other_bots(group):
    assert await group.say(ANNA, "/roll@dice_bot") == []
    assert await group.say(ANNA, "/pause@dice_bot") == []
    assert "don't know" in (await group.say(ANNA, "/roll"))[0]
    assert "don't know" in (await group.say(ANNA, "/roll@W_bot"))[0]


async def test_add_without_text_asks_and_takes_the_answer(group):
    assert "what you are looking for" in (await group.say(ANNA, "/add"))[0]
    assert await group.say(BEN, "sofa") == []
    assert await group.say(ANNA, "kommode bis 50") and group.bot.shop.asked


async def test_search_link_and_its_name(group, db):
    assert "Name this search" in (await group.say(ANNA, f"schau mal {LINK}"))[0]
    assert await group.say(BEN, "good idea") == []
    assert await group.say(BEN, "good idea", to=group.card) == []
    assert await group.say(ANNA, "yes!", to=group.message(BEN, text="good idea")) == []
    assert "<b>Lamps</b>" in (await group.say(ANNA, "Lamps"))[0]
    assert await group.say(ANNA, "great") == []  # only a number is possible now, and not needed
    assert "newest <b>12</b>" in (await group.say(BEN, "12", to=group.question))[0]
    await group.tap(BEN, "add:save")
    assert [s.name for s in await repo.list_searches(db)] == ["Lamps"]


async def test_reply_from_the_other_person_is_an_answer(group):
    await group.say(ANNA, LINK)
    assert "<b>Lamps</b>" in (await group.say(BEN, "Lamps", to=group.question))[0]


async def test_plain_answers_end_after_ten_minutes_but_replies_do_not(group, db, monkeypatch):
    s = await add(db)
    await group.tap(ANNA, f"s:{s.id}:rename")
    later = bot_module.time.monotonic() + 601
    monkeypatch.setattr(bot_module.time, "monotonic", lambda: later)
    assert await group.say(ANNA, "see you later") == []
    assert "Lamps" in (await group.say(ANNA, "Lamps", to=group.question))[0]


async def test_a_rating_does_not_take_over_the_open_step(group, db):
    await store_ad(db)
    s = (await repo.list_searches(db))[0]
    await group.tap(ANNA, f"s:{s.id}:price")
    await group.tap(BEN, "fb:1:up", message_id=7)
    assert await group.say(BEN, "20-100") == []
    assert "Saved" in (await group.say(ANNA, "20-100"))[0]


async def test_price_in_the_builder(group):
    await group.say(ANNA, "/add kommode")
    draft = group.bot.dialogs.pending
    await group.tap(BEN, f"f:{draft.revision}:go:3", message_id=draft.message_id)
    assert draft.view == "price"
    assert await group.say(ANNA, "80") == []  # Ben opened it
    await group.say(BEN, "80")
    assert draft.max_price == 80


async def test_single_ad_link_is_an_answer_only_to_replace_link(group, db):
    ad_link = f"{SITE}/s-anzeige/x/3000000001-88-945"
    s = await add(db)
    await group.tap(ANNA, f"s:{s.id}:rename")
    assert await group.say(ANNA, ad_link) == []
    await group.tap(ANNA, f"s:{s.id}:link")
    assert await group.say(ANNA, ad_link) and group.bot.previews == [ad_link]


async def test_both_can_rate(group, db):
    await store_ad(db)
    await group.tap(ANNA, "fb:1:up")
    await group.tap(BEN, "fb:1:down")
    assert [r[0] for r in await db.all("SELECT rating FROM feedback ORDER BY id")] == ["up", "down"]


# ---------------------------------------------------------------- other groups, moved groups

async def test_unknown_group_is_logged_once(group, caplog):
    caplog.set_level(logging.INFO)
    for _ in range(2):
        assert await group.say(ANNA, "/status", chat=-77) == []
    await group.update(message={**group.message(ANNA, text="/status"), "chat": {"id": 99, "type": "private"}})
    assert [r.getMessage() for r in caplog.records if "Ignoring" in r.getMessage()] == [
        "Ignoring a group that is not TELEGRAM_CHAT_ID: -77"]


async def test_moved_group_loses_and_repeats_nothing(group, db, tg):
    await store_ad(db)
    tg.fail["sendMessage"] = [MOVED]
    assert (await flush(db, group.bot)).sent == 1
    tries = tg.sent("sendMessage")
    assert [int(p["chat_id"]) for p in tries] == [GROUP, NEW_GROUP, NEW_GROUP]
    assert "Kommode 1" in tries[1]["text"] and str(NEW_GROUP) in tries[2]["text"]
    assert await repo.queued(db) == []
    assert await db.scalar("SELECT attempts FROM notifications") == 0
    assert await group.say(ANNA, "/status", chat=GROUP) == []
    assert await group.say(ANNA, "/status", chat=NEW_GROUP)


async def test_move_reported_by_telegram_is_announced_once(group, tg):
    old = group.message(ANNA, migrate_to_chat_id=NEW_GROUP)
    new = group.message(ANNA, NEW_GROUP, migrate_from_chat_id=GROUP)
    assert len(await group.update(message=old)) == 1
    assert await group.update(message=new) == []
    assert group.bot.chat_id == NEW_GROUP
    assert await group.update(message=group.message(ANNA, -9, migrate_from_chat_id=-8)) == []
    assert group.bot.chat_id == NEW_GROUP


@pytest.mark.parametrize("configured, used", [(GROUP, NEW_GROUP), (NEW_GROUP, NEW_GROUP), (42, 42)])
async def test_moved_group_after_a_restart(db, tg, configured, used):
    await repo.kv_set(db, chat_moved=f"{GROUP}:{NEW_GROUP}")
    b = TelegramBot(TOKEN, configured, db, SETTINGS, no_preview, min_interval=0, request=tg)
    await b.start()
    assert b.chat_id == used
    await b.stop()


@pytest.mark.parametrize("value, ok", [("42", True), ("-1001234", True), ("0", False), ("-", False), ("--5", False),
                                       ("@group", False), ("", False)])
def test_chat_id_setting(monkeypatch, tmp_path, value, ok):
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123:abc")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", value)
    if ok:
        assert load_secrets(tmp_path / "none").chat_id == int(value)
    else:
        with pytest.raises(ConfigError):
            load_secrets(tmp_path / "none")
