"""One run over all searches, then sending. Used by the scheduler, the bot and the CLI."""
from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from contextvars import ContextVar

from . import health
from .collector.collect import Blocked, collect, store
from .collector.fetch import FetchError, HttpFetcher, Pacer
from .collector.preview import Preview, preview
from .config import Settings
from .models import AdSummary, RunStats, Search
from .notify.base import Notifier
from .notify.sender import flush
from .storage import repo
from .storage.db import Database

log = logging.getLogger(__name__)
run_id_var: ContextVar[int | None] = ContextVar("run_id", default=None)


class _Rollback(Exception):
    pass


class Watcher:
    def __init__(self, db: Database, settings: Settings, notifier: Notifier | None = None,
                 fetcher: Callable[[], HttpFetcher] | None = None):
        self.db, self.settings, self.notifier = db, settings, notifier
        c = settings.collector
        pacer = Pacer(c.min_delay_seconds, c.max_delay_seconds)
        self._fetcher = fetcher or (lambda: HttpFetcher(pacer))
        self._collecting = asyncio.Lock()
        self._sending = asyncio.Lock()
        self._tasks: set[asyncio.Task] = set()

    # ---- used by the bot

    async def run_now(self) -> bool:
        if self._collecting.locked():
            return False
        task = asyncio.create_task(self.guarded("run", self.run))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return True

    async def set_paused(self, paused: bool) -> None:
        if paused:
            await repo.kv_set(self.db, paused="1")
        else:
            await repo.kv_set(self.db, paused=None, backoff_until=None, block_streak=None,
                              resumed_at=repo.ts(repo.now_utc()))

    async def preview(self, text: str) -> Preview:
        async with self._fetcher() as f:
            return await preview(f, text)

    # ---- running

    async def guarded(self, name: str, job) -> None:
        """Run a job; an unexpected error becomes an alert instead of ending the service."""
        try:
            await job()
        except Exception as e:
            await health.crash(self.db, name, e)
            await self.send_queued()

    async def run(self) -> RunStats | None:
        """Collect and send. None when a run is already going."""
        if self._collecting.locked():
            log.info("run skipped, one is already going")
            return None
        async with self._collecting:
            if await repo.kv_get(self.db, "paused"):
                run_id = await repo.start_run(self.db, "skipped", "paused")
                log.info("run skipped, paused", extra={"run_id": run_id})
                return RunStats(run_id, "skipped", error="paused")
            until = repo.parse_ts(await repo.kv_get(self.db, "backoff_until"))
            if until and until > repo.now_utc():
                stats = RunStats(await repo.start_run(self.db, "skipped", "backoff"), "skipped", error="backoff")
                log.info("run skipped, backing off", extra={"run_id": stats.run_id})
            else:
                stats = await self._collect_all()
        if stats.outcome == "skipped":
            await self.send_queued()
        else:
            stats.notified = await self.send_queued()
            async with self.db.tx() as conn:
                await conn.execute("UPDATE runs SET notified=? WHERE id=?", (stats.notified, stats.run_id))
        return stats

    async def send_queued(self) -> int:
        if self.notifier is None:
            return 0
        async with self._sending:
            return await flush(self.db, self.notifier)

    async def _collect_all(self) -> RunStats:
        s = RunStats(await repo.start_run(self.db))
        token = run_id_var.set(s.run_id)
        try:
            async with asyncio.timeout(self.settings.collector.run_timeout_seconds):
                await self._searches(s)
        except TimeoutError:
            s.outcome, s.error = "error", "run timed out"
        except Blocked as e:
            s.outcome, s.error = "blocked", str(e)
        except BaseException as e:
            s.outcome, s.error = "error", type(e).__name__
            raise
        finally:
            await repo.finish_run(self.db, s)
            log.info("run finished", extra={"outcome": s.outcome, "pages": s.pages_fetched, "cards": s.cards_parsed,
                                            "new": s.new_ads, "rejected": s.rejected, "error": s.error})
            run_id_var.reset(token)
        await health.after_run(self.db, s)
        return s

    async def _searches(self, s: RunStats) -> None:
        done: set[int] = set()
        net_errors = 0
        async with self._fetcher() as fetcher:
            # Re-read the list each time, so a search added mid-run still starts right away.
            while search := next((x for x in await repo.due_searches(self.db) if x.id not in done), None):
                done.add(search.id)
                try:
                    got = await collect(self.db, fetcher, search, self.settings, s)
                    async with self.db.tx() as conn:
                        await store(conn, self.db, search, got, self.settings, s)
                    net_errors = 0
                except FetchError as e:
                    s.outcome, s.error = "error", f"{search.name}: {e}"
                    log.warning("search failed", extra={"search_id": search.id, "error": str(e)})
                    net_errors += 1
                    if net_errors == 2:  # most likely offline; no point in timing out on every search
                        return
                except Blocked:
                    raise
                except Exception as e:
                    s.outcome, s.error = "error", f"{search.name}: {type(e).__name__}"
                    await health.crash(self.db, f"Search {search.name}", e)

    async def dry_run(self) -> list[tuple[Search, list[AdSummary], RunStats]]:
        """Full run without lasting changes: every write is rolled back."""
        out = []
        async with self._fetcher() as fetcher:
            for search in await repo.due_searches(self.db):
                s = RunStats()
                got = await collect(self.db, fetcher, search, self.settings, s)
                try:
                    async with self.db.tx() as conn:
                        ads = await store(conn, self.db, search, got, self.settings, s)
                        raise _Rollback
                except _Rollback:
                    out.append((search, ads, s))
        return out

    async def close(self) -> None:
        for t in self._tasks:
            t.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
