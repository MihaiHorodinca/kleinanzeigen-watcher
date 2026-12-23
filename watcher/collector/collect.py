"""One search, one run: fetch -> parse -> dedupe -> judge -> store."""
from __future__ import annotations

import html
import logging
from dataclasses import dataclass, field
from datetime import datetime

from ..config import BERLIN, Settings
from ..models import AdSummary, MatchStatus, ParsedPage, RunStats, Search, SearchState
from ..rules import evaluate
from ..storage import repo
from ..storage.db import Database
from .fetch import Fetcher, FetchError
from .links import page_url
from .parse import parse_page

log = logging.getLogger(__name__)
FIRST_RUN_MAX_PAGES = 3
PAGE_SIZE = 25


class Blocked(Exception):
    pass


@dataclass
class Collected:
    started: datetime
    ads: list[AdSummary] = field(default_factory=list)  # newest first, as listed
    zero_cards: bool = False


async def fetch_page(fetcher: Fetcher, url: str) -> ParsedPage:
    return (await fetch_page_and_html(fetcher, url))[0]


async def fetch_page_and_html(fetcher: Fetcher, url: str) -> tuple[ParsedPage, str]:
    r = await fetcher.get(url)
    if r.status in (403, 429):
        raise Blocked(f"HTTP {r.status}")
    if r.status != 200:
        raise FetchError(f"HTTP {r.status}")
    page = parse_page(r.html, repo.now_utc())
    if page.is_blocked:
        raise Blocked("captcha or consent page")
    # The site labels a genuine zero-result page. Nothing at all means a block page or new markup.
    if not page.cards and not page.parse_errors and not page.is_empty:
        raise Blocked("page without any ads")
    return page, r.html


def is_old(ad: AdSummary, cutoff: datetime | None) -> bool:
    """Posted before the search (or its current link) started watching."""
    if cutoff is None or ad.posted_at is None:
        return False
    if ad.posted_date_only:  # no time shown: the cutoff's own day is ambiguous, so it counts as new
        return ad.posted_at.astimezone(BERLIN).date() < cutoff.astimezone(BERLIN).date()
    return ad.posted_at < cutoff


async def collect(db: Database, fetcher: Fetcher, search: Search, settings: Settings, stats: RunStats) -> Collected:
    """Read as many pages as needed. Writes nothing."""
    out = Collected(repo.now_utc())
    seen: set[str] = set()
    first = not search.first_run_done
    limit = FIRST_RUN_MAX_PAGES if first else settings.collector.max_pages
    for n in range(1, limit + 1):
        page = await fetch_page(fetcher, page_url(search.link, n))
        live = [a for a in page.cards if not a.is_top and a.posted_at]
        stats.pages_fetched += 1
        stats.cards_parsed += len(page.cards)
        stats.parse_errors += page.parse_errors
        stats.top_skipped += len(page.cards) - len(live)
        if n == 1:
            out.zero_cards = not page.cards
        fresh = [a for a in live if a.ad_id not in seen]
        seen.update(a.ad_id for a in fresh)
        out.ads += fresh
        if not fresh or (page.total_count is not None and page.total_count <= n * PAGE_SIZE):
            break
        if first:
            if len(out.ads) >= search.initial_lookback:
                break
        elif (await repo.known_ids(db, search.id, (a.ad_id for a in live))
              or any(is_old(a, search.baseline_before) for a in live)):
            break
        elif n == limit:
            log.warning("catch_up_limit", extra={"search_id": search.id, "pages": n})
    return out


async def store(conn, db: Database, used: Search, got: Collected, settings: Settings, stats: RunStats) -> list[AdSummary]:
    """Judge and store one search's ads. Call inside `db.tx()`: all of it lands, or none.

    Returns the ads that were queued for sending.
    """
    search = await repo.get_search(db, used.id)
    if search is None or search.state is not SearchState.ACTIVE or search.link != used.link:
        log.info("search changed during the run, result dropped", extra={"search_id": used.id})
        return []
    now, first = repo.now_utc(), not search.first_run_done
    known = await repo.known_ids(db, search.id, (a.ad_id for a in got.ads))
    passed: list[AdSummary] = []
    new = checked = 0
    for i, ad in enumerate(got.ads):
        await repo.upsert_ad(conn, ad, now)
        if ad.ad_id in known:
            continue
        old = i >= search.initial_lookback if first else is_old(ad, search.baseline_before)
        await repo.insert_match(conn, ad.ad_id, search, MatchStatus.BASELINE if old else MatchStatus.NEW, now)
        if old:
            continue
        new += 1
        checked += 1
        if reject := evaluate(ad, search, settings.global_rules):
            stats.rejected += 1
            await repo.set_match(conn, ad.ad_id, search.id, MatchStatus.REJECTED, now, reject.rule, reject.detail)
        else:
            passed.append(ad)

    if first:
        await repo.queue_header(
            conn, f"🔎 New search <b>{html.escape(search.name)}</b>: {len(passed)} of {checked} recent ads pass",
            search.id, stats.run_id, now)
    queued = []
    # Starter batch newest first; later runs oldest first, so the newest ends up lowest in the chat.
    for ad in passed if first else reversed(passed):
        ok = await repo.queue_match(conn, ad.ad_id, search.id, stats.run_id, "starter" if first else "regular", now)
        await repo.set_match(conn, ad.ad_id, search.id, MatchStatus.QUEUED if ok else MatchStatus.DUPLICATE, now)
        if ok:
            queued.append(ad)
    stats.new_ads += new
    zero_streak = search.zero_streak + 1 if got.zero_cards else 0
    if zero_streak == 3 and await repo.usually_has_results(db, search.id):
        stats.zero_card_searches.append(search.name)
    await repo.finish_search_run(conn, search.id, now=got.started, new_ads=new, first_run=first, zero_streak=zero_streak)
    return queued
