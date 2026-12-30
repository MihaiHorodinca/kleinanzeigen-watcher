"""Nightly copy of the database, and restoring one."""
from __future__ import annotations

import os
import re
import shutil
import sqlite3
from contextlib import closing
from datetime import datetime, timedelta
from pathlib import Path

from . import repo
from .db import Database

KEEP = 7
_NAME = re.compile(r"watcher-\d{4}-\d\d-\d\d\.db")


def existing(folder: Path) -> list[Path]:
    return sorted(p for p in folder.glob("watcher-*.db") if _NAME.fullmatch(p.name)) if folder.exists() else []


def is_due(folder: Path) -> bool:
    files = existing(folder)
    return not files or datetime.now() - datetime.fromtimestamp(files[-1].stat().st_mtime) > timedelta(hours=24)


async def backup(db: Database, data: Path, folder: Path) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    # Built next to the live file, then copied: the backup folder may be a Windows mount in Docker.
    tmp, target = data / "backup.tmp", folder / f"watcher-{datetime.now():%Y-%m-%d}.db"
    tmp.unlink(missing_ok=True)
    try:
        await db.vacuum_into(tmp)
        partial = target.with_suffix(".partial")
        shutil.copyfile(tmp, partial)
        os.replace(partial, target)
    finally:
        tmp.unlink(missing_ok=True)
    for old in existing(folder)[:-KEEP]:
        old.unlink()
    await repo.kv_set(db, last_backup=repo.ts(repo.now_utc()))
    return target


def restore(source: Path, target: Path, *, force: bool = False) -> None:
    """Put a backup in place. The service must be stopped."""
    if target.exists() and not force:
        raise FileExistsError(f"{target} already exists; use --force to replace it (the old file is kept as .before-restore)")
    with closing(sqlite3.connect(f"{source.resolve().as_uri()}?mode=ro", uri=True)) as c:
        if c.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
            raise ValueError(f"{source} is damaged")
        c.execute("SELECT MAX(version) FROM schema_version").fetchone()
    target.parent.mkdir(parents=True, exist_ok=True)
    partial = target.with_suffix(".partial")
    shutil.copyfile(source, partial)
    if target.exists():
        with closing(sqlite3.connect(target)) as c:  # folds the WAL into the file being kept
            c.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        os.replace(target, target.with_suffix(".before-restore"))
    for suffix in ("-wal", "-shm"):  # leftovers would be applied to the restored file
        Path(f"{target}{suffix}").unlink(missing_ok=True)
    os.replace(partial, target)
