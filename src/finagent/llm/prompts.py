from __future__ import annotations

from ..ingest.news import NewsItem
from ..strategy.indicators import Setup

SYSTEM_FILTER = (
    "You are a cautious trading analyst. You receive a rule-based trade setup and recent headlines. "
    "Decide whether the news backdrop supports or contradicts the setup. You do NOT set size, stop or target. "
    'Reply with ONLY JSON: {"decision":"take"|"skip","news_bias":"bullish"|"bearish"|"neutral",'
    '"confidence":0..1,"reason":"<one short sentence>","sentiment":-1..1,"catalyst_index":<int|null>}. '
    "sentiment is the overall tone of the headlines for this asset (-1 bearish, 0 neutral, +1 bullish); "
    "catalyst_index is the number of the single most relevant headline (null if none). "
    "Skip if headlines clearly contradict the direction "
    "or a major event (rate decision, CPI, NFP, hack, regulatory action) makes the trade unsafe."
)

SYSTEM_SUMMARY = (
    "You write neutral one-sentence summaries of financial headlines for a public page. No advice, no hype. "
    'Reply with ONLY JSON: {"items":[{"index":0,"summary":"..."}]} where index matches the input numbering. '
    "Each summary is max 160 characters."
)


def filter_prompt(setup: Setup, headlines: list[NewsItem]) -> str:
    lines = "\n".join(f"{i}. {h.title} ({h.source})" for i, h in enumerate(headlines[:10])) or "(no recent headlines)"
    return (
        f"Setup: {setup.symbol} {setup.side.upper()} entry {setup.entry:.4f} stop {setup.sl:.4f} "
        f"target {setup.tp:.4f} RR {setup.rr:.2f}. Strategy: {setup.tag} ({setup.detail}). "
        f"Higher-timeframe bias: {setup.htf_bias}.\nHeadlines:\n{lines}"
    )


def summary_prompt(items: list[NewsItem]) -> str:
    return "\n".join(f"{i}. {it.title} -- {it.summary[:200]}" for i, it in enumerate(items))
