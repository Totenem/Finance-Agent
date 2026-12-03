"""Free URL shortening for Facebook posts (is.gd, TinyURL fallback). Falls back to the original URL on any failure.

Only public news URLs are sent; nothing about the user, the account or the trades.
"""
from __future__ import annotations

import logging

import httpx

log = logging.getLogger(__name__)


class Shortener:
    def __init__(self, client: httpx.Client | None = None):
        self.http = client or httpx.Client(timeout=10, headers={"User-Agent": "finagent/0.1"})
        self._cache: dict[str, str] = {}

    def shorten(self, url: str) -> str:
        if url in self._cache:
            return self._cache[url]
        short = url
        for endpoint in ("https://is.gd/create.php", "https://tinyurl.com/api-create.php"):
            try:
                params = {"format": "simple", "url": url} if "is.gd" in endpoint else {"url": url}
                r = self.http.get(endpoint, params=params)
                text = r.text.strip()
                if r.status_code == 200 and text.startswith("http") and len(text) < len(url):
                    short = text
                    break
            except Exception as exc:
                log.warning("shortener %s failed: %s", endpoint.split('/')[2], type(exc).__name__)
        if short == url and len(url) > 80:
            log.warning("could not shorten a long url; posting it as is")
        self._cache[url] = short
        return short
