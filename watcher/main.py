"""The service: scheduler and Discord bot side by side in one process."""
from __future__ import annotations

import asyncio
import logging
import signal
from datetime import time, timedelta

from . import logs
from .config import BERLIN, load_paths, load_secrets, load_settings
from .notify.bot import DiscordBot
from .pipeline import Watcher
from .scheduler import Job, Scheduler
from .scorer import Scorer
from .storage import backup, repo
from .storage.db import Database

log = logging.getLogger(__name__)


def _on_stop(stop: asyncio.Event) -> None:
    loop = asyncio.get_running_loop()
    for name in ("SIGINT", "SIGTERM", "SIGBREAK"):
        if sig := getattr(signal, name, None):
            try:
                loop.add_signal_handler(sig, stop.set)
            except NotImplementedError:  # Windows
                signal.signal(sig, lambda *_: loop.call_soon_threadsafe(stop.set))


async def serve() -> None:
    paths = load_paths()
    settings, secrets = load_settings(paths.config), load_secrets()
    token = secrets.bot_token.get_secret_value()
    logs.setup(paths.logs, token)
    stop = asyncio.Event()
    _on_stop(stop)
    db = await Database.open(paths.db)
    try:
        await repo.close_stale_runs(db)
        scorer = Scorer(secrets.deepseek_key, settings.scoring) if secrets.deepseek_key else None
        watcher = Watcher(db, settings, scorer=scorer)
        bot = DiscordBot(token, secrets.server_id, db, settings, watcher.preview, watcher.check, home=secrets.home)
        bot.controls, watcher.notifier = watcher, bot

        async def maintain() -> None:
            target = await backup.backup(db, paths.data, paths.backups)
            log.info("maintenance", extra={"backup": target.name, "deleted": await repo.cleanup(db)})

        s = settings.schedule
        jobs = [
            Job("collect", lambda: watcher.guarded("Run", watcher.run),
                every=timedelta(minutes=s.interval_minutes), jitter=s.jitter_seconds),
            Job("maintenance", lambda: watcher.guarded("Maintenance", maintain),
                daily_at=time.fromisoformat(s.maintenance_time)),
        ]
        await bot.start()
        log.info("started")
        try:
            if backup.is_due(paths.backups):  # the PC may have been off at night
                await watcher.guarded("Maintenance", maintain)
            loop_task = asyncio.create_task(Scheduler(jobs, BERLIN).run())
            stop_task = asyncio.create_task(stop.wait())
            await asyncio.wait({loop_task, stop_task}, return_when=asyncio.FIRST_COMPLETED)
            failed = loop_task.done()
            loop_task.cancel()
            stop_task.cancel()
            await asyncio.gather(loop_task, stop_task, return_exceptions=True)
            await watcher.close()
            if failed:
                loop_task.result()
        finally:
            await bot.stop()
    finally:
        await db.close()
        log.info("stopped")
