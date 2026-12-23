"""What the pipeline needs from a messenger. Other automations can reuse this interface."""
from __future__ import annotations

from typing import Protocol

from ..models import AdSummary


class SendError(Exception):
    """`counts` is False for network trouble, which must not use up a message's attempts."""

    def __init__(self, message: str, *, counts: bool):
        super().__init__(message)
        self.counts = counts


class Notifier(Protocol):
    async def send_card(self, search_name: str, ad: AdSummary) -> int: ...

    async def send_text(self, html: str) -> int: ...
