"""SQLite connection, transactions and migrations."""
from __future__ import annotations

import asyncio
import re
from contextlib import asynccontextmanager
from importlib.resources import files
from pathlib import Path

import aiosqlite


class Database:
    """One connection shared by the scheduler and the bot.

    Every write goes through `tx()`. Its lock stops one task's statements from landing
    inside (and being rolled back with) another task's transaction.
    """

    def __init__(self, conn: aiosqlite.Connection):
        self.conn = conn
        self._lock = asyncio.Lock()

    @classmethod
    async def open(cls, path: Path | str) -> Database:
        if str(path) != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        conn = await aiosqlite.connect(path, isolation_level=None)
        try:
            conn.row_factory = aiosqlite.Row
            await conn.execute("PRAGMA journal_mode=WAL")
            await conn.execute("PRAGMA foreign_keys=ON")
            await conn.execute("PRAGMA busy_timeout=10000")
            db = cls(conn)
            await db._migrate()
        except BaseException:
            await conn.close()
            raise
        return db

    async def close(self) -> None:
        async with self._lock:
            await self.conn.close()

    @asynccontextmanager
    async def tx(self):
        async with self._lock:
            await self.conn.execute("BEGIN IMMEDIATE")
            try:
                yield self.conn
                await self.conn.execute("COMMIT")
            except BaseException:
                if self.conn.in_transaction:
                    await self.conn.execute("ROLLBACK")
                raise

    async def all(self, sql: str, params=()) -> list[aiosqlite.Row]:
        async with self.conn.execute(sql, params) as cur:
            return list(await cur.fetchall())

    async def one(self, sql: str, params=()) -> aiosqlite.Row | None:
        async with self.conn.execute(sql, params) as cur:
            return await cur.fetchone()

    async def scalar(self, sql: str, params=()):
        row = await self.one(sql, params)
        return row[0] if row else None

    async def vacuum_into(self, target: Path) -> None:
        async with self._lock:
            await self.conn.execute("VACUUM INTO ?", (str(target),))

    async def _migrate(self) -> None:
        await self.conn.execute(
            "CREATE TABLE IF NOT EXISTS schema_version (version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL)"
        )
        current = await self.scalar("SELECT COALESCE(MAX(version), 0) FROM schema_version")
        scripts = sorted(
            (int(m[1]), f)
            for f in files("watcher.storage").joinpath("migrations").iterdir()
            if (m := re.fullmatch(r"(\d+)_\w+\.sql", f.name))
        )
        for version, script in scripts:
            if version > current:
                # One script, so schema change and version row commit or fail together.
                try:
                    await self.conn.executescript(
                        "BEGIN IMMEDIATE;\n" + script.read_text(encoding="utf-8")
                        + f"\nINSERT INTO schema_version VALUES ({version}, "
                        "strftime('%Y-%m-%dT%H:%M:%fZ','now'));\nCOMMIT;"
                    )
                except BaseException:
                    if self.conn.in_transaction:
                        await self.conn.execute("ROLLBACK")
                    raise
