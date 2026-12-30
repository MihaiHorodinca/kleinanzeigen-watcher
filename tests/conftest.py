from pathlib import Path

import httpx
import pytest

from tests.fake_discord import SERVER, Phone, Server
from tests.helpers import SETTINGS, FakeNotifier, FakeSite
from tests.shop import FakeShop
from watcher.collector.fetch import HttpFetcher, Pacer
from watcher.notify.bot import DiscordBot
from watcher.pipeline import Watcher
from watcher.storage import repo
from watcher.storage.db import Database


@pytest.fixture
async def db():
    d = await Database.open(":memory:")
    yield d
    await d.close()


@pytest.fixture
def site(monkeypatch):
    return FakeSite(monkeypatch)


@pytest.fixture
def notifier():
    return FakeNotifier()


@pytest.fixture
async def watcher(db, site, notifier):
    w = Watcher(db, SETTINGS, notifier, lambda: site)
    yield w
    await w.close()


@pytest.fixture
def fixtures():
    return Path(__file__).parent / "fixtures"


# ---------------------------------------------------------------- the Discord bot

class FakeControls:
    def __init__(self, db):
        self.db, self.runs, self.busy = db, 0, False

    async def run_now(self) -> bool:
        self.runs += not self.busy
        return not self.busy

    async def set_paused(self, paused: bool) -> None:
        await repo.kv_set(self.db, paused="1" if paused else None)


@pytest.fixture
def server():
    return Server()


@pytest.fixture
def shop():
    return FakeShop()


@pytest.fixture
def bot(db, server, shop):
    pacer = Pacer(0, 0)
    w = Watcher(db, SETTINGS, None, lambda: HttpFetcher(pacer, transport=httpx.MockTransport(shop)))
    server.bot = DiscordBot("a.b.c", SERVER, db, SETTINGS, w.preview, w.check, FakeControls(db), client=server)
    return server.bot


@pytest.fixture
async def phone(bot, server):
    """One person's phone, with the bot connected."""
    await bot.on_ready()
    yield Phone(server)
    await server.settle()


@pytest.fixture
def other(phone, server):
    return Phone(server, user=2)
