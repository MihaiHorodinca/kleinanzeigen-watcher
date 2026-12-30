"""Command line: python -m watcher <command>"""
from __future__ import annotations

import argparse
import asyncio
import sqlite3
import sys
from pathlib import Path

from . import logs
from .collector.links import LinkError
from .config import ConfigError, load_paths, load_settings
from .models import NewSearch
from .pipeline import Watcher
from .storage import backup, repo
from .storage.db import Database


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="watcher")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("serve", help="run the service (scheduler and Discord bot)")
    c = sub.add_parser("collect", help="one run now, without sending")
    c.add_argument("--once", action="store_true", required=True)
    c.add_argument("--dry-run", action="store_true", help="print what would be sent, change nothing")
    s = sub.add_parser("search", help="manage searches").add_subparsers(dest="action", required=True)
    s.add_parser("list")
    a = s.add_parser("add")
    a.add_argument("link")
    a.add_argument("--name", required=True)
    a.add_argument("--min-price", type=int)
    a.add_argument("--max-price", type=int)
    a.add_argument("--starter", type=int, choices=range(10, 51), metavar="10-50")
    t = sub.add_parser("taste", help="the taste description for the AI reviewer").add_subparsers(dest="action", required=True)
    t.add_parser("show")
    t.add_parser("set", help="replace it with the text from standard input")
    sub.add_parser("backup", help="write a backup now")
    r = sub.add_parser("restore", help="replace the database with a backup (stop the service first)")
    r.add_argument("file", type=Path)
    r.add_argument("--force", action="store_true")
    return p


async def _with_db(args) -> None:
    paths = load_paths()
    settings = load_settings(paths.config)
    logs.setup(None)
    db = await Database.open(paths.db)
    try:
        watcher = Watcher(db, settings)
        if args.cmd == "backup":
            print(await backup.backup(db, paths.data, paths.backups))
        elif args.cmd == "taste":
            if args.action == "set":
                await repo.kv_set(db, taste=sys.stdin.read().strip() or None)
            print(await repo.kv_get(db, "taste") or "No taste description: ads are not scored.")
        elif args.cmd == "search" and args.action == "list":
            for s in await repo.list_searches(db):
                print(f"{s.id}  {s.name}  [{s.state}] v{s.version}  {s.min_price_eur or 0}-{s.max_price_eur or '∞'} €  {s.link}")
        elif args.cmd == "search":
            v, d = await watcher.preview(args.link), settings.search_defaults
            search = await repo.add_search(db, NewSearch(
                name=args.name, link=v.link, source_link=v.source_link, filter_summary=v.filter_summary,
                min_price_eur=v.min_price if args.min_price is None else args.min_price,
                max_price_eur=v.max_price if args.max_price is None else args.max_price,
                allow_vb_without_price=d.allow_vb_without_price, allow_free=d.allow_free,
                initial_lookback=args.starter or d.initial_lookback))
            print(f"Added {search.name} (id {search.id}): {v.filter_summary} · {v.total} results")
            print("\n".join(v.warnings + [f"  {t}" for t in v.sample_titles]))
        elif args.dry_run:
            for search, ads, stats in await watcher.dry_run():
                print(f"{search.name}: {stats.new_ads} new, {stats.rejected} rejected, {len(ads)} would be sent")
                for ad in ads:
                    price = f"{ad.price_eur} €" if ad.price_eur is not None else ""
                    print(f"  {ad.title} | {price} {ad.price_type} | {ad.location_text} | {ad.url}")
        else:
            print(await watcher.run())
    finally:
        await db.close()


def main() -> int:
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8")
    args = _parser().parse_args()
    try:
        if args.cmd == "serve":
            from .main import serve
            asyncio.run(serve())
        elif args.cmd == "restore":
            target = load_paths().db
            backup.restore(args.file, target, force=args.force)
            print(f"Restored {args.file} to {target}")
        else:
            asyncio.run(_with_db(args))
    except sqlite3.IntegrityError:
        print("A search with this name already exists.", file=sys.stderr)
        return 1
    except (ConfigError, LinkError, OSError, ValueError) as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
