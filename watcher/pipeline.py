"""One run over all searches, then sending. Used by the scheduler, the bot and the CLI."""
from __future__ import annotations

import asyncio
import logging
import random
from collections.abc import Callable
from contextvars import ContextVar
from dataclasses import replace
from datetime import datetime, timedelta

from . import health, streak
from .collector.check import Checked, check
from .collector.collect import Blocked, collect, store
from .collector.details import load_ad
from .collector.fetch import Fetcher, FetchError, HttpFetcher, Pacer
from .collector.links import LinkError, Query
from .collector.preview import Preview, preview
from .config import BERLIN, Settings
from .models import AdSummary, MatchStatus, Queued, RunStats, Search
from .notify.base import Notifier
from .notify.sender import flush
from .rules import block_words
from .scorer import Scorer
from .storage import repo
from .storage.db import Database

log = logging.getLogger(__name__)
run_id_var: ContextVar[int | None] = ContextVar("run_id", default=None)
RESEND_SECONDS = (30, 60, 120, 300, 600)  # after an outage; the last one repeats
AD_PAGE_FAILURES = 3  # in a row; then most likely the connection is down
SCORE_FAILURES = 3  # in a row; then the rest of the run goes without scores
MAX_SLEEP = 30  # re-check the wall clock often, so a resend is not late after the PC slept


def resend_wait(failures: int) -> float:
    """Seconds until the next try, after this many failures before this one."""
    return RESEND_SECONDS[min(failures, len(RESEND_SECONDS) - 1)] * random.uniform(0.9, 1.1)


class _Rollback(Exception):
    pass


class Watcher:
    def __init__(self, db: Database, settings: Settings, notifier: Notifier | None = None,
                 fetcher: Callable[[], HttpFetcher] | None = None, scorer: Scorer | None = None):
        self.db, self.settings, self.notifier, self.scorer = db, settings, notifier, scorer
        c = settings.collector
        pacer = Pacer(c.min_delay_seconds, c.max_delay_seconds)
        self._fetcher = fetcher or (lambda: HttpFetcher(pacer))
        self._collecting = asyncio.Lock()
        self._sending = asyncio.Lock()
        self._tasks: set[asyncio.Task] = set()
        self._outages = 0  # failed tries in a row
        self._resend_at: datetime | None = None  # set while undelivered messages wait for a connection
        self._resender: asyncio.Task | None = None

    # ---- used by the bot

    async def run_now(self) -> bool:
        if self._collecting.locked():
            return False
        self._spawn("run", self.run)
        return True

    def _spawn(self, name: str, job) -> asyncio.Task:
        task = asyncio.create_task(self.guarded(name, job))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return task

    async def set_paused(self, paused: bool) -> None:
        await streak.pause(self.db, self.settings.outage, paused)
        if paused:
            await repo.kv_set(self.db, paused="1")
        else:
            await repo.kv_set(self.db, paused=None, backoff_until=None, block_streak=None,
                              resumed_at=repo.ts(repo.now_utc()))

    async def preview(self, text: str) -> Preview:
        async with self._fetcher() as f:
            return await preview(f, text)

    async def check(self, query: Query) -> Checked:
        """One page for the search builder. After a block it waits like the runs do."""
        until = repo.parse_ts(await repo.kv_get(self.db, "backoff_until"))
        if until and until > repo.now_utc():
            raise LinkError(f"Kleinanzeigen blocked the watcher, so it asks for nothing until "
                            f"{until.astimezone(BERLIN):%d.%m. %H:%M}.")
        async with self._fetcher() as f:
            return await check(f, query)

    # ---- running

    async def guarded(self, name: str, job) -> None:
        """Run a job; an unexpected error becomes an alert instead of ending the service."""
        try:
            await job()
        except Exception as e:
            await health.crash(self.db, name, e)
            await self._trouble()
            await self.send_queued()

    async def run(self) -> RunStats | None:
        """Collect and send. None when a run is already going."""
        if self._collecting.locked():
            log.info("run skipped, one is already going")
            return None
        async with self._collecting:
            started = repo.now_utc()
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
                await self._deliver(stats)
                await repo.finish_run(self.db, stats)
                if stats.outcome == "ok" and await streak.good(self.db, self.settings.outage, started):
                    await self.send_queued(resend=True)
        if self.notifier:
            await self.notifier.refresh()
        return stats

    async def _deliver(self, s: RunStats) -> None:
        """Send the matches, each with what its own page adds. Many of them take minutes."""
        if s.outcome == "blocked":
            s.notified = await self.send_queued()
            return
        async with self._fetcher() as fetcher:
            pages = _AdPages(self, fetcher, s)
            s.notified = await self.send_queued(prepare=pages.prepare)
        if pages.blocked:
            s.outcome, s.error = "blocked", str(pages.blocked)
            await health.blocked(self.db, s.error)
            await self._trouble()
            s.notified += await self.send_queued()  # the alert
        elif s.outcome == "ok":
            await repo.kv_set(self.db, block_streak=None, backoff_until=None)

    async def send_queued(self, *, resend: bool = False, prepare=None) -> int:
        """Send what is queued. If the connection fails, keep trying in the background."""
        if self.notifier is None:
            return 0
        async with self._sending:
            done = await flush(self.db, self.notifier, resend=resend, prepare=prepare)
            if done.lost:
                await self._trouble()
            if done.outage is None:
                self._outages, self._resend_at = 0, None
            else:
                self._resend_at = repo.now_utc() + timedelta(seconds=resend_wait(self._outages))
                self._outages += 1
        if self._resend_at and (self._resender is None or self._resender.done()):
            self._resender = self._spawn("Resend", self._resend)
        return done.sent

    async def _resend(self) -> None:
        """Only sends, never asks the site for anything. A run that gets through ends it."""
        while self._resend_at:
            wait = (self._resend_at - repo.now_utc()).total_seconds()
            if wait > 0:
                await asyncio.sleep(min(wait, MAX_SLEEP))
            elif await repo.kv_get(self.db, "paused"):
                self._resend_at = None  # Resume starts a run, which sends the queue
            else:
                await self.send_queued(resend=True)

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
        if s.outcome == "blocked":
            await self._trouble()
        return s

    async def _trouble(self) -> None:
        await streak.trouble(self.db, self.settings.outage)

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
                    await self._trouble()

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


class _AdPages:
    """Completes one run's matches from their own pages and has them scored. After a block it asks the site for nothing more."""

    def __init__(self, watcher: Watcher, fetcher: Fetcher, stats: RunStats):
        self.db, self.rules = watcher.db, watcher.settings.global_rules
        self._fetcher, self._stats, self._scorer = fetcher, stats, watcher.scorer
        self.blocked: Blocked | None = None
        self._failures = self._unscored = 0

    async def prepare(self, q: Queued) -> Queued | None:
        """The match with its page and score, as far as they can be had. None: no card."""
        q = await self._complete(q)
        if q is None or q.ad.score or self._scorer is None or self._unscored >= SCORE_FAILURES:
            return q
        score = await self._scorer.review(self.db, q.ad, await repo.get_search(self.db, q.search_id))
        self._unscored = 0 if score else self._unscored + 1
        return replace(q, ad=replace(q.ad, score=score))

    async def _complete(self, q: Queued) -> Queued | None:
        ad = q.ad
        if ad.page_state or self.blocked or self._failures >= AD_PAGE_FAILURES:
            return q
        self._stats.pages_fetched += 1
        try:
            page = await load_ad(self._fetcher, ad)
        except Blocked as e:
            self.blocked = e
            return q
        except FetchError as e:
            self._failures += 1
            log.warning("ad page failed", extra={"ad": ad.ad_id, "error": str(e)})
            await repo.save_page(self.db, ad.ad_id, "failed")
            return q
        self._failures = 0
        if page is None:
            log.info("ad is gone", extra={"ad": ad.ad_id})
            await repo.save_page(self.db, ad.ad_id, "gone")
            await repo.drop(self.db, q, MatchStatus.GONE)
            return None
        await repo.save_page(self.db, ad.ad_id, "ok", page)
        ad = replace(ad, page_state="ok", description=page.description, attributes=page.attributes, position=page.position)
        return await self._judge(replace(q, ad=ad))

    async def _judge(self, q: Queued) -> Queued | None:
        """The block words once more, now that the whole description is known."""
        while True:
            search = await repo.get_search(self.db, q.search_id)
            reject = block_words(replace(q.ad, snippet=q.ad.description or q.ad.snippet), search, self.rules)
            if not reject:
                return q
            self._stats.rejected += 1
            other = await repo.drop(self.db, q, MatchStatus.REJECTED, reject.rule, reject.detail)
            if other is None:
                return None
            q = replace(q, search_id=other)
