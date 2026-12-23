import sqlite3
from datetime import timedelta

import pytest

from tests.helpers import ad, add
from watcher.models import MatchStatus, SearchState
from watcher.storage import backup, repo
from watcher.storage.db import Database


async def versions(db):
    return [(r["version"], r["changed_by"]) for r in await db.all("SELECT * FROM search_versions ORDER BY version")]


async def test_each_criteria_change_writes_one_version_and_states_write_none(db):
    s = await add(db)
    await repo.update_criteria(db, s.id, max_price_eur=80, block_words=("ikea",))
    await repo.set_state(db, s.id, SearchState.PAUSED)
    await repo.set_state(db, s.id, SearchState.ARCHIVED)
    s = await repo.restore_search(db, s.id)
    assert await versions(db) == [(1, "add"), (2, "edit"), (3, "restore")]
    assert s.state == "active" and s.max_price_eur == 80 and s.block_words == ("ikea",)
    export = (await repo.export_searches(db))["searches"][0]
    assert len(export["history"]) == 3 and export["history"][1]["criteria"]["block_words"] == ["ikea"]


async def test_failed_change_leaves_no_trace(db):
    s = await add(db)
    await add(db, "other")
    with pytest.raises(sqlite3.IntegrityError):
        await repo.update_criteria(db, s.id, name="Other")
    assert (await repo.get_search(db, s.id)).version == 1
    assert await db.scalar("SELECT COUNT(*) FROM search_versions") == 2


async def test_cleanup_keeps_what_is_still_listed_or_was_sent(db):
    s, now = await add(db), repo.now_utc()
    old = now - timedelta(days=100)
    async with db.tx() as c:
        for n, status in ((1, MatchStatus.REJECTED), (2, MatchStatus.REJECTED), (3, MatchStatus.NOTIFIED)):
            await repo.upsert_ad(c, ad(n), old)
            await repo.insert_match(c, str(n), s, status, old)
        await repo.upsert_ad(c, ad(2), now)  # seen again today
        await c.execute("INSERT INTO runs (started_at) VALUES (?)", (repo.ts(old),))
    assert await repo.cleanup(db) == {"matches": 1, "ads": 1, "runs": 1}
    assert [r["ad_id"] for r in await db.all("SELECT ad_id FROM ads ORDER BY 1")] == ["2", "3"]


async def test_backup_rotates_and_restores(tmp_path):
    db = await Database.open(tmp_path / "data" / "watcher.db")
    await add(db)
    folder = tmp_path / "backups"
    assert backup.is_due(folder)
    folder.mkdir()
    for d in range(1, 10):
        (folder / f"watcher-2020-01-0{d}.db").touch()
    (folder / "watcher-mine.db").touch()
    made = await backup.backup(db, tmp_path / "data", folder)
    assert len(backup.existing(folder)) == 7 and made in backup.existing(folder)
    assert (folder / "watcher-mine.db").exists() and not backup.is_due(folder)
    await add(db, "later")
    await db.close()

    live = tmp_path / "data" / "watcher.db"
    with pytest.raises(FileExistsError):
        backup.restore(made, live)
    backup.restore(made, live, force=True)
    db = await Database.open(live)
    assert [s.name for s in await repo.list_searches(db)] == ["Kommode"]
    await db.close()
    assert live.with_suffix(".before-restore").exists()


async def test_reopening_does_not_migrate_twice(tmp_path):
    for _ in range(2):
        db = await Database.open(tmp_path / "w.db")
        assert await db.scalar("SELECT COUNT(*) FROM schema_version") == 1
        await db.close()
