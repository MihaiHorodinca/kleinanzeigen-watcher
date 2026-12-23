"""The real Application and Bot, on top of a fake HTTP layer."""
from __future__ import annotations

import asyncio
import json
import logging

import pytest
from telegram import Update
from telegram.error import InvalidToken, NetworkError, TimedOut
from telegram.request import BaseRequest

from tests.helpers import SETTINGS, ad, add
from watcher.models import MatchStatus
from watcher.notify.base import SendError
from watcher.notify.bot import COMMANDS, TelegramBot
from watcher.storage import repo

TOKEN = "123:SECRET"
CHAT = 42


class FakeTelegram(BaseRequest):
    """Records calls. `fail[method]` holds errors to give first: (code, description) or an exception."""

    def __init__(self):
        self.calls: list[tuple[str, dict]] = []
        self.fail: dict[str, list] = {}
        self.next_id = 100

    read_timeout = 5

    async def initialize(self):
        pass

    async def shutdown(self):
        pass

    async def do_request(self, url, method, request_data=None, **_):
        name = url.rsplit("/", 1)[1]
        params = dict(request_data.parameters) if request_data else {}
        if request_data and request_data.multipart_data:
            params["files"] = request_data.multipart_data
        self.calls.append((name, params))
        if self.fail.get(name):
            error = self.fail[name].pop(0)
            if isinstance(error, Exception):
                raise error
            code, text, *extra = error
            return code, json.dumps({"ok": False, "description": text, "parameters": extra[0] if extra else {}}).encode()
        return 200, json.dumps({"ok": True, "result": await self._result(name, params)}).encode()

    async def _result(self, name, params):
        if name == "getMe":
            return {"id": 1, "is_bot": True, "first_name": "W", "username": "w_bot"}
        if name == "getUpdates":
            await asyncio.sleep(0.01)
            return []
        if name.startswith("send") or name == "editMessageText":
            self.next_id += 1
            return {"message_id": self.next_id, "date": 1, "chat": {"id": CHAT, "type": "private"}}
        return True

    def sent(self, *names: str) -> list[dict]:
        names = names or ("sendMessage", "sendPhoto", "sendDocument", "editMessageText")
        return [p for n, p in self.calls if n in names]


class FakeControls:
    def __init__(self, db):
        self.db, self.runs, self.free = db, 0, True

    async def run_now(self):
        self.runs += self.free
        return self.free

    async def set_paused(self, paused):
        await repo.kv_set(self.db, paused="1" if paused else None)


class Phone:
    """The owner's side of the chat."""

    def __init__(self, bot: TelegramBot, tg: FakeTelegram):
        self.bot, self.tg, self.n = bot, tg, 0

    async def _update(self, **data):
        self.n += 1
        await self.bot.app.process_update(Update.de_json({"update_id": self.n, **data}, self.bot.app.bot))

    async def say(self, text: str, chat: int = CHAT) -> str:
        message = {"message_id": self.n + 1, "date": 1, "chat": {"id": chat, "type": "private"}, "text": text}
        if text.startswith("/"):
            message["entities"] = [{"type": "bot_command", "offset": 0, "length": len(text.split()[0])}]
        await self._update(message=message)
        return self.last

    async def tap(self, data: str, *, chat: int | None = CHAT, message_id: int | None = None, markup=None) -> str | None:
        """Taps a button on the bot's latest message. Returns the toast."""
        query = {"id": "q", "from": {"id": CHAT, "is_bot": False, "first_name": "M"}, "chat_instance": "c", "data": data}
        if chat is not None:
            query["message"] = {"message_id": message_id or self.tg.next_id, "date": 1,
                                "chat": {"id": chat, "type": "private"}, "text": "x"}
            if markup:
                query["message"]["reply_markup"] = markup.to_dict()
        before = len(self.tg.sent("answerCallbackQuery"))
        await self._update(callback_query=query)
        answers = self.tg.sent("answerCallbackQuery")[before:]
        if chat == CHAT:
            assert len(answers) == 1, "every tap is answered once"
            return answers[0].get("text")
        assert not answers

    @property
    def last(self) -> str:
        sent = self.tg.sent()
        return (sent[-1].get("text") or "") if sent else ""

    @property
    def buttons(self) -> dict[str, str]:
        markup = self.tg.sent()[-1].get("reply_markup") or {"inline_keyboard": []}
        return {b["text"]: b.get("callback_data") for row in markup["inline_keyboard"] for b in row}


async def no_preview(_):
    raise AssertionError("unexpected preview")


@pytest.fixture
def tg():
    return FakeTelegram()


@pytest.fixture
async def bot(db, tg):
    b = TelegramBot(TOKEN, CHAT, db, SETTINGS, no_preview, min_interval=0, request=tg)
    b.controls = FakeControls(db)
    await b.app.initialize()
    yield b
    await b.stop()


@pytest.fixture
def phone(bot, tg):
    return Phone(bot, tg)


async def store_ad(db, n: int = 1, *, sent: bool = False):
    search = await add(db)
    now = repo.now_utc()
    async with db.tx() as conn:
        await repo.upsert_ad(conn, ad(n), now)
        await repo.insert_match(conn, str(n), search, MatchStatus.QUEUED, now)
        await repo.queue_match(conn, str(n), search.id, None, "regular", now)
    if sent:
        await repo.mark_sent(db, [q.id for q in await repo.queued(db)], 5)


# ---------------------------------------------------------------- guard

async def test_other_chats_are_ignored_silently(phone, tg, db):
    await store_ad(db)
    before = len(tg.calls)
    await phone.say("/pause", chat=99)
    await phone.say("https://www.kleinanzeigen.de/s-kommode/k0", chat=99)
    await phone.tap("fb:1:up", chat=99)
    await phone.tap("fb:1:up", chat=None)
    assert len(tg.calls) == before
    assert await repo.kv_get(db, "paused") is None
    assert await db.scalar("SELECT COUNT(*) FROM feedback") == 0


# ---------------------------------------------------------------- sending

async def test_card_with_and_without_photo(bot, tg):
    assert await bot.send_card("Lamps", ad(1, thumb_url="https://img/x.jpg")) == tg.next_id
    await bot.send_card("Lamps", ad(2))
    photo, text = tg.sent()
    assert photo["photo"] == "https://img/x.jpg" and photo["parse_mode"] == "HTML" and "<b>Kommode 1</b>" in photo["caption"]
    assert "<b>Kommode 2</b>" in text["text"] and text["reply_markup"]


async def test_bad_photo_falls_back_to_text(bot, tg):
    tg.fail["sendPhoto"] = [(400, "Bad Request: failed to get HTTP URL content")]
    await bot.send_card("Lamps", ad(1, thumb_url="https://img/x.jpg"))
    assert [n for n, _ in tg.calls if n.startswith("send")] == ["sendPhoto", "sendMessage"]


@pytest.mark.parametrize("error, counts", [
    (NetworkError("down"), False), (TimedOut(), False), ((502, "Bad Gateway"), False),
    ((429, "Too Many Requests", {"retry_after": 30}), False),
    ((403, "Forbidden: bot was blocked"), True), ((401, "Unauthorized"), True), ((400, "Bad Request: chat not found"), True),
])
async def test_send_errors(bot, tg, error, counts):
    tg.fail["sendMessage"] = [error]
    with pytest.raises(SendError) as e:
        await bot.send_text("x")
    assert e.value.counts is counts
    assert e.value.retry_after == (30 if isinstance(error, tuple) and error[0] == 429 else None)


async def test_photo_network_error_does_not_fall_back(bot, tg):
    tg.fail["sendPhoto"] = [NetworkError("down")]
    with pytest.raises(SendError) as e:
        await bot.send_card("Lamps", ad(1, thumb_url="https://img/x.jpg"))
    assert not e.value.counts and not tg.sent()[1:]


async def test_sends_are_spaced(bot, tg):
    bot._min_interval = 0.1
    loop = asyncio.get_running_loop()
    start = loop.time()
    await asyncio.gather(*(bot.send_text(str(n)) for n in range(3)))
    assert loop.time() - start >= 0.18
    assert [p["text"] for p in tg.sent()] == ["0", "1", "2"]


# ---------------------------------------------------------------- feedback

async def test_feedback_is_stored_and_changed(phone, tg, db):
    from watcher.notify.cards import card_keyboard
    await store_ad(db)
    assert await phone.tap("fb:1:up", markup=card_keyboard(ad(1))) == "Saved 👍"
    assert await phone.tap("fb:1:down", markup=card_keyboard(ad(1), "up")) == "Saved 👎"
    assert [r["rating"] for r in await db.all("SELECT rating FROM feedback ORDER BY id")] == ["up", "down"]
    row = tg.sent("editMessageReplyMarkup")[-1]["reply_markup"]["inline_keyboard"][0]
    assert [b["text"] for b in row] == ["🔗 Open", "👍", "✅ 👎"] and row[0]["url"] == ad(1).url


async def test_repeated_tap_and_unknown_buttons(phone, tg, db):
    from watcher.notify.cards import card_keyboard
    await store_ad(db)
    tg.fail["editMessageReplyMarkup"] = [(400, "Bad Request: message is not modified")]
    assert await phone.tap("fb:1:up", markup=card_keyboard(ad(1), "up")) == "Saved 👍"
    assert "out of date" in await phone.tap("fb:1:sideways")
    assert "out of date" in await phone.tap("nonsense")
    assert "Sample" in await phone.tap("fb:sample:up")


# ---------------------------------------------------------------- commands

async def test_every_menu_command_answers(phone, tg):
    for name in COMMANDS:
        before = len(tg.sent())
        await phone.say(f"/{name}")
        assert len(tg.sent()) == before + 1, name
    assert "/help" in await phone.say("/nope")


async def test_pause_resume_run(phone, bot, db):
    await phone.say("/pause")
    assert await repo.kv_get(db, "paused") == "1"
    assert "Paused" in await phone.say("/status")
    assert "paused" in await phone.say("/run") and bot.controls.runs == 0
    assert "checking now" in await phone.say("/resume") and bot.controls.runs == 1
    bot.controls.free = False
    assert "already" in await phone.say("/run")


async def test_today_and_status(phone, db):
    assert "No matches" in await phone.say("/today")
    await store_ad(db, sent=True)
    assert "Kommode 1</a>" in await phone.say("/today")
    assert "1 new · 1 passed the rules · 1 sent" in await phone.say("/status")


async def test_export(phone, tg, db):
    await add(db)
    await phone.say("/export")
    [(filename, content, mime)] = tg.sent("sendDocument")[0]["files"].values()
    assert filename.endswith(".json") and mime == "application/json"
    assert json.loads(content)["searches"][0]["name"] == "Kommode"


async def test_handler_crash_is_reported_without_the_token(phone, bot, caplog):
    async def crash(_):
        raise RuntimeError(f"bad url https://api.telegram.org/bot{TOKEN}/x")
    bot.controls.set_paused = crash
    assert "Something went wrong" in await phone.say("/pause")
    assert "RuntimeError" in caplog.text and TOKEN not in caplog.text


# ---------------------------------------------------------------- lifecycle

@pytest.fixture
def fresh(db, tg):
    return TelegramBot(TOKEN, CHAT, db, SETTINGS, no_preview, FakeControls(db), min_interval=0, request=tg)


async def test_start_and_stop(fresh, tg):
    await fresh.start()
    await asyncio.sleep(0.05)
    await fresh.stop()
    polls = tg.sent("getUpdates")
    assert polls and polls[0]["allowed_updates"] == ["message", "callback_query"]
    assert [c["command"] for c in tg.sent("setMyCommands")[0]["commands"]] == list(COMMANDS)


@pytest.mark.parametrize("method", ["getMe", "deleteWebhook"])
async def test_unreachable_at_startup_retries(fresh, tg, monkeypatch, method):
    monkeypatch.setattr("watcher.notify.bot.RETRY_SECONDS", (0.01,))
    tg.fail[method] = [NetworkError("down")] * 3
    await fresh.start()
    assert not fresh.app.updater.running
    await asyncio.sleep(0.3)
    assert fresh.app.updater.running and fresh.app.running
    await fresh.stop()


async def test_stop_while_unreachable(fresh, tg):
    tg.fail["getMe"] = [NetworkError("down")]
    await fresh.start()
    await fresh.stop()


async def test_bad_token_raises_without_showing_it(fresh, tg, caplog):
    caplog.set_level(logging.DEBUG, "watcher")
    tg.fail["getMe"] = [(401, "Unauthorized")]
    with pytest.raises(InvalidToken) as e:
        await fresh.start()
    assert TOKEN not in str(e.value) and TOKEN not in caplog.text
    await fresh.stop()
