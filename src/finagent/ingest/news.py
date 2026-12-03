"""News via free RSS feeds. No API keys required."""
from __future__ import annotations

import hashlib
import html
import logging
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from time import mktime

import feedparser

log = logging.getLogger(__name__)

_GN = "https://news.google.com/rss/search?hl=en-US&gl=US&ceid=US:en&q="

FEEDS: dict[str, list[str]] = {
    "forex": [
        "https://www.fxstreet.com/rss/news",
        _GN + "forex+dollar+currency+when:1d",
    ],
    "stocks": [
        "https://www.cnbc.com/id/100003114/device/rss/rss.html",
        _GN + "stock+market+wall+street+when:1d",
    ],
    "crypto": [
        "https://www.coindesk.com/arc/outboundfeeds/rss/",
        "https://cointelegraph.com/rss",
        _GN + "bitcoin+ethereum+solana+when:1d",
    ],
    "gold": [
        _GN + "gold+price+XAUUSD+when:1d",
        _GN + "gold+bullion+futures+when:1d",
    ],
}

# Items for these markets must mention one of the keywords (keeps off-topic headlines out of a section)
KEYWORDS: dict[str, re.Pattern] = {"gold": re.compile(r"\b(gold|xau|bullion)\b", re.I)}


@dataclass
class NewsItem:
    market: str
    title: str
    link: str
    source: str
    summary: str
    published: datetime

    @property
    def key(self) -> str:
        return hashlib.sha1(re.sub(r"\W+", "", self.title.lower()).encode()).hexdigest()[:16]


def _clean(text: str) -> str:
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", text or ""))).strip()


def parse_feed(market: str, parsed) -> list[NewsItem]:
    out: list[NewsItem] = []
    feed_title = _clean(getattr(parsed.feed, "title", ""))
    feed_title = re.split(r"\s*[:|]\s*", feed_title)[0].strip() or "unknown"   # "CoinDesk: Bitcoin, ..." -> "CoinDesk"
    for e in parsed.entries:
        ts = e.get("published_parsed") or e.get("updated_parsed")
        pub = datetime.fromtimestamp(mktime(ts), tz=timezone.utc) if ts else datetime.now(timezone.utc)
        src = e.get("source", {}).get("title") if isinstance(e.get("source"), dict) else None
        title = _clean(e.get("title", ""))
        if src and title.endswith(f" - {src}"):  # Google News appends the publisher to the title
            title = title[: -len(src) - 3].rstrip()
        if not title or not e.get("link"):
            continue
        out.append(NewsItem(market, title, e["link"], src or feed_title, _clean(e.get("summary", ""))[:400], pub))
    return out


def fetch_news(market: str, max_items: int = 15) -> list[NewsItem]:
    """Fetch, dedupe by title, newest first. A failing feed is logged and skipped."""
    items: list[NewsItem] = []
    for url in FEEDS.get(market, []):
        try:
            parsed = feedparser.parse(url, agent="finagent/0.1")
            items.extend(parse_feed(market, parsed))
        except Exception as exc:  # network/parse issue in one feed must not stop the others
            log.warning("feed failed market=%s url=%s err=%s", market, url, type(exc).__name__)
    kw = KEYWORDS.get(market)
    if kw:
        items = [i for i in items if kw.search(i.title)]
    seen: set[str] = set()
    uniq: list[NewsItem] = []
    for it in sorted(items, key=lambda i: i.published, reverse=True):
        if it.key not in seen:
            seen.add(it.key)
            uniq.append(it)
    return uniq[:max_items]


def digest_hash(items: list[NewsItem]) -> str:
    return hashlib.sha1("|".join(i.key for i in items).encode()).hexdigest()[:12]
