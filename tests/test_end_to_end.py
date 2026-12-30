"""The real fetcher against a local web server, and the whole service with a fake bot."""
import asyncio
import sqlite3
import threading
from contextlib import closing
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from tests.helpers import SETTINGS, FakeNotifier
from watcher import main
from watcher.collector.fetch import HttpFetcher, Pacer
from watcher.models import NewSearch
from watcher.pipeline import Watcher
from watcher.storage import backup, repo
from watcher.storage.db import Database


@pytest.fixture
def server():
    hits = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            hits.append(self.path)
            self.send_response(403)
            self.end_headers()

        def log_message(self, *_):
            pass
    srv = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield srv.server_port, hits
    srv.shutdown()
    srv.server_close()


async def test_a_server_answering_403_causes_exactly_one_alert(db, server, monkeypatch):
    port, hits = server
    await repo.add_search(db, NewSearch("Kommode", f"http://127.0.0.1:{port}/s-kommode/k0", "x"))
    monkeypatch.setattr("watcher.collector.collect.page_url", lambda link, n: link)
    bot = FakeNotifier()
    w = Watcher(db, SETTINGS, bot, lambda: HttpFetcher(Pacer(0, 0), allow=lambda _: True))
    for _ in range(4):
        assert (await w.run()).outcome == "blocked"
        await repo.kv_set(db, backoff_until=None)
    assert len(hits) == 4 and len(bot.texts) == 1


async def test_service_starts_runs_backs_up_and_stops_cleanly(tmp_path, monkeypatch):
    events = []

    class Bot(FakeNotifier):
        def __init__(self, *_, **__):
            super().__init__()

        async def start(self):
            events.append("start")

        async def stop(self):
            events.append("stop")

    stops = []
    monkeypatch.setattr(main, "DiscordBot", Bot)
    monkeypatch.setattr(main, "_on_stop", stops.append)
    monkeypatch.setattr(main.logs, "setup", lambda *_: None)
    for k, v in {"DATA": "data", "LOG": "logs", "BACKUP": "backups"}.items():
        monkeypatch.setenv(f"WATCHER_{k}_DIR", str(tmp_path / v))
    monkeypatch.setenv("DISCORD_BOT_TOKEN", "a.b.c")
    monkeypatch.setenv("DISCORD_SERVER_ID", "123456789012345678")

    def finished() -> bool:
        try:
            with closing(sqlite3.connect(f"file:{(tmp_path / 'data' / 'watcher.db').as_posix()}?mode=ro", uri=True)) as c:
                return bool(c.execute("SELECT 1 FROM runs WHERE outcome IS NOT NULL").fetchone())
        except sqlite3.OperationalError:  # not created yet
            return False
    service = asyncio.create_task(main.serve())
    async with asyncio.timeout(10):
        while not stops:
            await asyncio.sleep(0.01)
        while not finished():
            await asyncio.sleep(0.05)
        stops[0].set()
        await service
    assert events == ["start", "stop"] and len(backup.existing(tmp_path / "backups")) == 1
    db = await Database.open(tmp_path / "data" / "watcher.db")
    row = await repo.last_run(db)
    assert (row["outcome"], row["error"]) == ("ok", None)
    await db.close()
