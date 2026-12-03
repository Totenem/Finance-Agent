"""Fan a post out to channels, record it, dedupe, and honour the dry-run switch."""
from __future__ import annotations

import logging
from datetime import datetime, timezone

import html

from ..config import Settings
from ..logging_setup import log_error
from ..store.db import Store
from .formatter import to_facebook

log = logging.getLogger(__name__)


class Dispatcher:
    def __init__(self, settings: Settings, store: Store, telegram, facebook, shorten=None):
        self.s, self.store, self.telegram, self.facebook = settings, store, telegram, facebook
        self.shorten = shorten or (lambda u: u)

    def _already_sent(self, channel: str, key: str) -> bool:
        return bool(self.store.query(
            "SELECT 1 FROM posts WHERE channel=? AND dedupe_key=? AND status IN ('sent','dry_run')", (channel, key)))

    def _record(self, kind, channel, key, body, status, ext="", error_id="") -> None:
        self.store.insert("posts", {
            "ts": datetime.now(timezone.utc).isoformat(), "kind": kind, "channel": channel, "dedupe_key": key,
            "body": body, "status": status, "external_id": ext, "error_id": error_id,
        })

    def publish(self, kind: str, key: str, text: str, facebook: bool = True) -> None:
        """Telegram always (private). Facebook only when AUTO_PUBLISH is true, otherwise logged as dry_run."""
        targets = [(self.telegram, True)]
        if facebook:
            targets.append((self.facebook, self.s.auto_publish))
        for pub, live in targets:
            if self._already_sent(pub.channel, key):
                continue
            if not pub.enabled:
                log.info("channel %s not configured; skipping %s", pub.channel, kind)
                continue
            body = text if pub.channel == "telegram" else to_facebook(text, self.shorten)  # Facebook has no HTML
            if not live:
                log.info("[DRY-RUN %s %s]\n%s", pub.channel, kind, body)
                self._record(kind, pub.channel, key, body, "dry_run")
                continue
            try:
                ext = pub.send(body)
                self._record(kind, pub.channel, key, body, "sent", ext)
            except Exception as exc:
                eid = log_error(log, f"publish {pub.channel}/{kind}", exc)
                self._record(kind, pub.channel, key, text, "failed", error_id=eid)
                self.alert(f"{pub.channel} post '{kind}' failed [{eid}]")

    def alert(self, text: str) -> None:
        """Operational alert to the private Telegram chat only."""
        if self.telegram.enabled:
            try:
                self.telegram.send("⚠️ " + html.escape(text, quote=False))
            except Exception as exc:
                log_error(log, "telegram alert", exc)
