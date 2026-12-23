"""JSON lines to stderr and a daily rotated file, with the run id and without the bot token."""
from __future__ import annotations

import json
import logging
import sys
from datetime import UTC, datetime
from logging.handlers import TimedRotatingFileHandler
from pathlib import Path

from .pipeline import run_id_var

_STANDARD = set(vars(logging.makeLogRecord({}))) | {"message", "asctime"}


class JsonFormatter(logging.Formatter):
    def __init__(self, secret: str | None = None):
        super().__init__()
        self.secret = secret

    def format(self, r: logging.LogRecord) -> str:
        line = {"time": datetime.fromtimestamp(r.created, UTC).isoformat(timespec="milliseconds"),
                "level": r.levelname, "logger": r.name, "msg": r.getMessage()}
        if (run_id := run_id_var.get()) is not None:
            line["run_id"] = run_id
        line |= {k: v for k, v in vars(r).items() if k not in _STANDARD}
        if r.exc_info:
            line["traceback"] = self.formatException(r.exc_info)
        text = json.dumps(line, ensure_ascii=False, default=str)
        return text.replace(self.secret, "***") if self.secret else text


def setup(folder: Path | None, secret: str | None = None) -> None:
    handlers: list[logging.Handler] = [logging.StreamHandler(sys.stderr)]
    if folder:
        folder.mkdir(parents=True, exist_ok=True)
        handlers.append(TimedRotatingFileHandler(folder / "watcher.log", when="midnight", backupCount=14, encoding="utf-8"))
    for h in handlers:
        h.setFormatter(JsonFormatter(secret))
    logging.basicConfig(level=logging.INFO, handlers=handlers, force=True)
    for noisy in ("httpx", "httpcore"):  # they log request URLs, and Telegram's contain the token
        logging.getLogger(noisy).setLevel(logging.WARNING)
