from __future__ import annotations

import logging
import threading
import time
from typing import Callable

import httpx

from .formatter import to_plain

log = logging.getLogger(__name__)

COMMANDS = [
    ("today", "Today's trades, P&L and win rate"),
    ("week", "This week's stats"),
    ("month", "This month's stats"),
    ("stats", "Full dashboard (today/week/month/all-time)"),
    ("report", "Build this week's markdown report (private) and show the headline numbers"),
    ("help", "List commands"),
]


class TelegramError(RuntimeError):
    pass


class TelegramPublisher:
    channel = "telegram"

    def __init__(self, token: str, chat_id: str, client: httpx.Client | None = None):
        self.token, self.chat_id = token, chat_id
        self.http = client or httpx.Client(timeout=15)

    @property
    def enabled(self) -> bool:
        return bool(self.token and self.chat_id)

    def _call(self, method: str, **payload):
        return self.http.post(f"https://api.telegram.org/bot{self.token}/{method}", json=payload)

    def send(self, text: str) -> str:
        """Send HTML-formatted text. If Telegram rejects the markup, resend as plain text."""
        r = self._call("sendMessage", chat_id=self.chat_id, text=text[:4096], parse_mode="HTML",
                       disable_web_page_preview=True)
        if r.status_code == 400 and "parse entities" in r.text:
            log.warning("telegram rejected HTML markup; resending as plain text")
            r = self._call("sendMessage", chat_id=self.chat_id, text=to_plain(text)[:4096],
                           disable_web_page_preview=True)
        if r.status_code != 200:
            # never include the URL (it contains the token)
            raise TelegramError(f"Telegram sendMessage HTTP {r.status_code}: {r.text[:200]}")
        return str(r.json()["result"]["message_id"])

    def set_commands(self) -> None:
        self._call("setMyCommands", commands=[{"command": c, "description": d} for c, d in COMMANDS])


class CommandListener(threading.Thread):
    """Long-polls Telegram for commands. Only the configured chat is answered; everyone else is ignored."""

    def __init__(self, tg: TelegramPublisher, handler: Callable[[str], str | None]):
        super().__init__(daemon=True, name="telegram-commands")
        self.tg, self.handler = tg, handler

    def run(self) -> None:
        try:
            self.tg.set_commands()
        except Exception as exc:
            log.warning("setMyCommands failed: %s", type(exc).__name__)
        offset = None
        while True:
            try:
                payload = {"timeout": 50, "allowed_updates": ["message"]}
                if offset is not None:
                    payload["offset"] = offset
                r = httpx.post(f"https://api.telegram.org/bot{self.tg.token}/getUpdates", json=payload, timeout=65)
                if r.status_code != 200:
                    log.warning("telegram getUpdates HTTP %s", r.status_code)
                    time.sleep(15)
                    continue
                for u in r.json().get("result", []):
                    offset = u["update_id"] + 1
                    self.handle_update(u)
            except Exception as exc:  # network blips must not kill the listener
                log.warning("telegram listener error: %s", type(exc).__name__)
                time.sleep(10)

    def handle_update(self, u: dict) -> None:
        msg = u.get("message") or {}
        if str(msg.get("chat", {}).get("id")) != str(self.tg.chat_id):
            return  # not the owner's chat
        text = (msg.get("text") or "").strip()
        if not text.startswith("/"):
            return
        cmd = text.split()[0].split("@")[0].lower()
        reply = self.handler(cmd)
        if reply:
            self.tg.send(reply)
