"""Delivers queued notifications. Whatever fails stays queued; pipeline.py decides when to try again."""
from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from ..models import Queued
from ..storage import repo
from ..storage.db import Database
from .base import Notifier, SendError

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class Flushed:
    sent: int                       # ads delivered
    lost: int = 0                   # ads Discord has rejected for good
    outage: SendError | None = None  # no connection: the rest was not tried


async def flush(db: Database, notifier: Notifier, *, resend: bool = False,
                prepare: Callable[[Queued], Awaitable[Queued | None]] | None = None) -> Flushed:
    """Send everything queued.

    `prepare` completes an ad right before its turn; None means it gets no card. It still runs
    for the rest when Discord is unreachable, so that a resend needs nothing from the site.

    `resend=True` leaves out messages Discord has already rejected: their few attempts
    stay spread over the runs instead of being used up within minutes.
    """
    sent, lost, outage = 0, 0, None
    for q in await repo.queued(db):
        if resend and q.attempts:
            continue
        if q.ad and prepare:
            q = await prepare(q)
        if q is None or outage:
            continue
        try:
            if q.ad:
                message_id = await notifier.send_card(q.search_id, q.ad)
            else:
                message_id = await notifier.send_text(q.search_id, q.text or "", silent=q.silent)
        except SendError as e:
            log.warning("send_failed", extra={"notification": q.id, "error": str(e)})
            lost += await repo.mark_send_error(db, q.id, str(e), counts=e.counts) and bool(q.ad)
            if not e.counts:
                outage = e
                if prepare is None:
                    break
        else:
            await repo.mark_sent(db, q.id, message_id)
            sent += bool(q.ad)
    return Flushed(sent, lost, outage)
