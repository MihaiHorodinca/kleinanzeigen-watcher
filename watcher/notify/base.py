"""What the pipeline needs from a messenger."""
from __future__ import annotations

from typing import Protocol

from ..models import AdSummary


class SendError(Exception):
    """`counts` is False for trouble that is not the message's fault, which must not use up its attempts.

    `retry_after`: seconds the messenger asked to wait, if it named a time.
    """

    def __init__(self, message: str, *, counts: bool, retry_after: float | None = None):
        super().__init__(message)
        self.counts, self.retry_after = counts, retry_after


class Notifier(Protocol):
    async def send_card(self, search_id: int, ad: AdSummary) -> int:
        """Returns the message's ID, like `send_text`."""

    async def send_text(self, search_id: int | None, text: str) -> int:
        """Plain text about one search, or about the watcher itself."""

    async def refresh(self) -> None:
        """Show the current state. Never raises."""
