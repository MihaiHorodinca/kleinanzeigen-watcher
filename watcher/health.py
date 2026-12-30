"""Turns run results into backoff and alerts."""
from __future__ import annotations

import logging
from datetime import timedelta

from .models import RunStats, SearchState
from .storage import repo
from .storage.db import Database

log = logging.getLogger(__name__)
BACKOFF_MINUTES = (30, 60, 120)
QUIET = timedelta(hours=12)
DRIFT_SHARE = 0.2


async def alert(db: Database, kind: str, text: str, cooldown: timedelta = timedelta(hours=6)) -> None:
    if await repo.queue_alert(db, kind, f"⚠️ {text}", cooldown):
        log.warning("alert", extra={"alert": kind})


async def crash(db: Database, where: str, error: BaseException) -> None:
    log.error("crash in %s", where, exc_info=error)
    await alert(db, "crash", f"{where} failed: {type(error).__name__}. Details are in the log. The watcher keeps running.")


async def blocked(db: Database, reason: str) -> None:
    """Wait longer after every block in a row, and say so right away."""
    streak = int(await repo.kv_get(db, "block_streak") or 0) + 1
    minutes = BACKOFF_MINUTES[min(streak, len(BACKOFF_MINUTES)) - 1]
    await repo.kv_set(db, block_streak=str(streak),
                      backoff_until=repo.ts(repo.now_utc() + timedelta(minutes=minutes)))
    again = f", {streak} times in a row" if streak > 1 else ""
    await alert(db, "blocked", f"Kleinanzeigen blocked the watcher{again} ({reason}). Nothing is checked until "
                               f"the next try in {minutes} min.")


async def after_run(db: Database, s: RunStats) -> None:
    if s.outcome == "blocked":
        await blocked(db, s.error or "")

    total = s.cards_parsed + s.parse_errors
    if total and s.parse_errors / total > DRIFT_SHARE:
        await alert(db, "parser_drift", f"{s.parse_errors} of {total} ads could not be read. The site's markup may have changed.")
    elif s.zero_card_searches:
        await alert(db, "parser_drift", f"No ads in 3 runs in a row for: {', '.join(s.zero_card_searches)}.")
    if s.outcome == "ok":
        await _check_quiet(db)


async def _check_quiet(db: Database) -> None:
    active = await repo.list_searches(db, SearchState.ACTIVE)
    if not active:
        return
    # Time spent paused or without any search is not silence.
    marks = [min(a.created_at for a in active), await repo.last_new_ad_at(db),
             repo.parse_ts(await repo.kv_get(db, "resumed_at"))]
    if repo.now_utc() - max(m for m in marks if m) > QUIET:
        await alert(db, "no_new_ads", "No new ads in any search for 12 hours.")
