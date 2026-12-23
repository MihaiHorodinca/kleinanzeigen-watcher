"""Delivers queued notifications. Whatever fails stays queued for the next run."""
from __future__ import annotations

import logging

from ..models import Queued
from ..storage import repo
from ..storage.db import Database
from .base import Notifier, SendError
from .cards import summary_html

log = logging.getLogger(__name__)
MAX_CARDS = 8  # more regular matches than this ...
NEWEST = 5     # ... and only the newest few get a card, the rest one summary


async def flush(db: Database, notifier: Notifier) -> int:
    """Send everything queued. Returns the number of ads delivered."""
    rows = await repo.queued(db)
    regular = [q for q in rows if q.kind == "match" and q.batch == "regular"]
    summary: list[Queued] = []
    if len(regular) > MAX_CARDS:
        log.warning("many_matches", extra={"count": len(regular)})
        by_age = sorted(regular, key=lambda q: (q.ad.posted_at is not None, q.ad.posted_at or 0, q.id))
        summary = by_age[:-NEWEST]
    skip = {q.id for q in summary}
    sent = 0
    for q in rows:
        if q.id in skip:
            continue
        ok = await _deliver(db, [q], lambda q=q: (
            notifier.send_card(q.search_name or "", q.ad) if q.ad else notifier.send_text(q.text or "")))
        if ok is None:
            return sent
        sent += bool(ok and q.ad)
    if summary:
        async def send_summary() -> int:
            msg = 0
            for text in summary_html([(q.search_name or "", q.ad) for q in reversed(summary)],
                                     f"{len(summary)} more matches (the rules may be too loose)"):
                msg = await notifier.send_text(text)
            return msg
        if await _deliver(db, summary, send_summary):
            sent += len(summary)
    return sent


async def _deliver(db: Database, items: list[Queued], send) -> bool | None:
    """True = sent, False = rejected, None = no connection, so stop trying."""
    ids = [q.id for q in items]
    try:
        msg_id = await send()
    except SendError as e:
        log.warning("send_failed", extra={"notifications": ids, "error": str(e)})
        await repo.mark_send_error(db, ids, str(e), counts=e.counts)
        return False if e.counts else None
    await repo.mark_sent(db, ids, msg_id)
    return True
