"""Delivers queued notifications. Whatever fails stays queued; pipeline.py decides when to try again."""
from __future__ import annotations

import logging
from dataclasses import dataclass

from ..storage import repo
from ..storage.db import Database
from .base import Notifier, SendError

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class Flushed:
    sent: int                       # ads delivered
    outage: SendError | None = None  # no connection: the rest was not tried


async def flush(db: Database, notifier: Notifier, *, resend: bool = False) -> Flushed:
    """Send everything queued.

    `resend=True` leaves out messages Discord has already rejected: their few attempts
    stay spread over the runs instead of being used up within minutes.
    """
    sent = 0
    for q in await repo.queued(db):
        if resend and q.attempts:
            continue
        try:
            if q.ad:
                message_id = await notifier.send_card(q.search_id, q.ad)
            else:
                message_id = await notifier.send_text(q.search_id, q.text or "")
        except SendError as e:
            log.warning("send_failed", extra={"notification": q.id, "error": str(e)})
            await repo.mark_send_error(db, q.id, str(e), counts=e.counts)
            if not e.counts:
                return Flushed(sent, e)
        else:
            await repo.mark_sent(db, q.id, message_id)
            sent += bool(q.ad)
    return Flushed(sent)
