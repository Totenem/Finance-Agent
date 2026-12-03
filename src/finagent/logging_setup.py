"""Logging with unique error IDs so any failure can be traced from Telegram/log to code."""
from __future__ import annotations

import logging
import sys
import uuid

_SECRET_HINTS = ("token", "secret", "key", "password")


def setup_logging(level: int = logging.INFO) -> None:
    logging.basicConfig(
        level=level,
        stream=sys.stdout,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    logging.getLogger("httpx").setLevel(logging.WARNING)  # httpx logs full URLs (can contain tokens)


def new_error_id() -> str:
    return "ERR-" + uuid.uuid4().hex[:8].upper()


def log_error(log: logging.Logger, where: str, exc: BaseException) -> str:
    """Log an exception with a unique id and return the id (safe to show to the user)."""
    eid = new_error_id()
    log.error("[%s] %s failed: %s: %s", eid, where, type(exc).__name__, scrub(str(exc)), exc_info=False)
    return eid


def scrub(text: str, limit: int = 500) -> str:
    """Trim long error text; callers must never pass raw credentials in messages."""
    return text if len(text) <= limit else text[:limit] + "...[truncated]"
