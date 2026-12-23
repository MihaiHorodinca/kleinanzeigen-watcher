"""Small job loop: interval or daily jobs, one at a time. Knows nothing about the watcher."""
from __future__ import annotations

import asyncio
import logging
import random
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

log = logging.getLogger(__name__)
MAX_SLEEP = 30  # re-check the wall clock often, so a job is not late after the PC slept


@dataclass
class Job:
    name: str
    func: Callable[[], Awaitable[object]]
    every: timedelta | None = None  # set this ...
    daily_at: time | None = None    # ... or this
    jitter: float = 0               # seconds, +/-
    base: datetime = field(init=False)
    due: datetime = field(init=False)

    def start(self, now: datetime) -> None:
        self.base = self.due = now if self.every else self._next_daily(now)

    def advance(self, now: datetime) -> None:
        """Next time slot after now. Missed slots are skipped, not caught up one by one."""
        if self.every:
            slots = max(1, (now - self.base) // self.every + 1)
            self.base += self.every * slots
        else:
            self.base = self._next_daily(now)
        self.due = max(now, self.base + timedelta(seconds=random.uniform(-self.jitter, self.jitter)))

    def _next_daily(self, now: datetime) -> datetime:
        day = now.replace(hour=self.daily_at.hour, minute=self.daily_at.minute, second=0, microsecond=0)
        return day if day > now else day + timedelta(days=1)


class Scheduler:
    def __init__(self, jobs: list[Job], tz: ZoneInfo, sleep=asyncio.sleep, clock=None):
        self.jobs = jobs
        self._sleep, self._now = sleep, clock or (lambda: datetime.now(tz))

    async def run(self) -> None:
        for j in self.jobs:
            j.start(self._now())
        while True:
            job = min(self.jobs, key=lambda j: j.due)
            while (wait := job.due.timestamp() - self._now().timestamp()) > 0:
                await self._sleep(min(wait, MAX_SLEEP))
            try:
                await job.func()
            except Exception:
                log.exception("job %s failed", job.name)
            job.advance(self._now())
