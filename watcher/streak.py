"""How long the watcher has run without trouble: an outage, a block, a crash or an ad that could not be delivered."""
from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta

from .storage import repo
from .storage.db import Database

MILESTONES = (7, 30, 100, 365)  # days
WORTH_BEATING = timedelta(days=1).total_seconds()  # a shorter record is no news
_TIMES = ("since", "last_good", "paused_at")


@dataclass
class Streak:
    since: datetime | None = None      # None after trouble, until the next good check
    last_good: datetime | None = None  # end of the last successful check
    paused_at: datetime | None = None
    record: float = 0                  # seconds, of the streaks that have ended
    cheered: int = 0                   # the last milestone announced in this streak
    beaten: bool = False               # announced that this streak is the new record

    def out(self, now: datetime, limit: timedelta) -> bool:
        return self.last_good is not None and (self.paused_at or now) - self.last_good > limit

    def seconds(self, now: datetime, limit: timedelta) -> float:
        """An outage counts from the last successful check, not from when it was noticed."""
        end = self.last_good if self.out(now, limit) else self.paused_at or now
        return (end - self.since).total_seconds() if self.since else 0

    def trouble(self, now: datetime, limit: timedelta) -> None:
        self.record = max(self.record, self.seconds(now, limit))
        self.since, self.cheered, self.beaten = None, 0, False

    def good(self, started: datetime, finished: datetime, limit: timedelta) -> bool:
        """A successful check. True when it ended an outage."""
        outage = self.out(started, limit)
        if outage:
            self.trouble(started, limit)
        self.since, self.last_good = self.since or finished, finished
        return outage

    def pause(self, now: datetime) -> None:
        self.paused_at = self.paused_at or now

    def resume(self, now: datetime) -> None:
        """As if the pause had not happened."""
        if self.paused_at:
            away = now - self.paused_at
            self.since, self.last_good = (t and t + away for t in (self.since, self.last_good))
            self.paused_at = None

    def cheer(self, now: datetime, limit: timedelta) -> str | None:
        """What there is to celebrate, once."""
        seconds, text = self.seconds(now, limit), None
        if self.record >= WORTH_BEATING and seconds > self.record and not self.beaten:
            self.beaten, text = True, f"🏆 New record: {span(seconds)} without trouble!"
        reached = max((d for d in MILESTONES if d * 86400 <= seconds), default=0)
        if reached > self.cheered:
            self.cheered, text = reached, f"🎉 {reached} days without trouble!"
        return text

    def line(self, now: datetime, limit: timedelta) -> str:
        if self.last_good is None:
            return ""
        record = f"record: {span(max(self.record, self.seconds(now, limit)))}"
        if self.since is None or self.out(now, limit):
            return f"🔧 No successful check since <t:{int(self.last_good.timestamp())}:R> · {record}"
        return f"🏆 {span(self.seconds(now, limit))} without trouble · {record}"


def span(seconds: float) -> str:
    n, unit = (int(seconds // 86400), "day") if seconds >= 86400 else (int(seconds // 3600), "hour")
    return f"{n} {unit}{'' if n == 1 else 's'}" if n else "less than an hour"


# ---------------------------------------------------------------- kept in kv, because run rows are deleted after 60 days

async def load(db: Database, wait: timedelta) -> Streak:
    if text := await repo.kv_get(db, "streak"):
        values = json.loads(text)
        return Streak(**values | {k: repo.parse_ts(values[k]) for k in _TIMES})
    s = Streak()  # the first time: from the runs still stored
    for r in await db.all("SELECT * FROM runs WHERE outcome IS NOT NULL AND finished_at IS NOT NULL ORDER BY id"):
        started, finished = repo.parse_ts(r["started_at"]), repo.parse_ts(r["finished_at"])
        if r["outcome"] == "blocked":
            s.trouble(finished, wait)
        elif r["outcome"] == "ok" or r["error"] == "paused":
            s.good(started, finished, wait)
    return s


async def _change(db: Database, wait: timedelta, change: Callable[[Streak], object]) -> object:
    """Read, change and write in one transaction: a tap on Pause can come in the middle of a run."""
    async with db.tx() as conn:
        s = await load(db, wait)
        result = change(s)
        values = asdict(s) | {k: repo.ts(getattr(s, k)) for k in _TIMES}
        await conn.execute("INSERT INTO kv VALUES ('streak',?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                           (json.dumps(values),))
    return result


async def trouble(db: Database, wait: timedelta) -> None:
    await _change(db, wait, lambda s: s.trouble(repo.now_utc(), wait))


async def pause(db: Database, wait: timedelta, paused: bool) -> None:
    await _change(db, wait, lambda s: (s.pause if paused else s.resume)(repo.now_utc()))


async def good(db: Database, wait: timedelta, started: datetime) -> bool:
    """After a successful check. True when there is something new to send."""
    now, before = repo.now_utc(), (await load(db, wait)).last_good
    outage, cheer = await _change(db, wait, lambda s: (s.good(started, now, wait), s.cheer(now, wait)))
    if outage and (text := await _about(db, before, started, wait)):
        return await repo.queue_alert(db, "outage", f"⚠️ {text}", timedelta())
    return bool(cheer) and await repo.queue_alert(db, "streak", cheer, timedelta())


async def _about(db: Database, before: datetime, started: datetime, wait: timedelta) -> str | None:
    """What the outage was. None for a block, which has its own alert."""
    rows = await db.all("SELECT started_at, outcome, error FROM runs WHERE started_at>? AND started_at<? ORDER BY started_at",
                        (repo.ts(before), repo.ts(started)))
    times = [before, *(repo.parse_ts(r["started_at"]) for r in rows), started]
    silent = max(b - a for a, b in zip(times, times[1:]))
    if silent > wait:
        return f"I was offline for {hours(silent)}. Now I'm back."
    if any(r["outcome"] == "blocked" for r in rows):
        return None
    return f"No check succeeded for {hours(started - before)}. Now they work again."


def hours(t: timedelta) -> str:
    n = round(t.total_seconds() / 3600)
    return f"{n} hours" if n > 1 else "about an hour"
