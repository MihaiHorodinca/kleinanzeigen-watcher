from pathlib import Path

import pytest

from tests.helpers import SETTINGS, FakeNotifier, FakeSite
from watcher.pipeline import Watcher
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
