"""Post templates. Telegram gets HTML (parse_mode=HTML); Facebook gets the plain-text rendering (to_plain).

All dynamic text is HTML-escaped here, so callers pass raw strings.
"""
from __future__ import annotations

import html
import re
from typing import Mapping, Sequence

DISCLAIMER_NEWS = "Educational only — not financial advice."
DISCLAIMER_TRADE = "Demo / paper execution — not financial advice."

MARKET_TITLES = {"forex": "FOREX", "stocks": "STOCKS", "crypto": "CRYPTO", "gold": "GOLD"}
TAG_LABELS = {"smc": "SMC", "sr": "S/R", "combo": "SMC + S/R"}


def esc(x) -> str:
    return html.escape(str(x), quote=False)


def code(x) -> str:
    return f"<code>{esc(x)}</code>"


def price(x: float) -> str:
    return f"{x:.2f}" if abs(x) >= 1 else f"{x:.6f}".rstrip("0").rstrip(".")


def to_plain(text: str) -> str:
    """HTML -> plain text for channels without HTML (Facebook). Links become bare URLs."""
    text = re.sub(r'<a href="([^"]+)">[^<]*</a>', r"\1", text)
    text = re.sub(r"<[^>]+>", "", text)
    return html.unescape(text)


def _style(text: str, upper: int, lower: int, digit: int | None) -> str:
    out = []
    for ch in text:
        if "A" <= ch <= "Z":
            out.append(chr(upper + ord(ch) - 65))
        elif "a" <= ch <= "z":
            out.append(chr(lower + ord(ch) - 97))
        elif digit is not None and "0" <= ch <= "9":
            out.append(chr(digit + ord(ch) - 48))
        else:
            out.append(ch)
    return "".join(out)


def _bold(t: str) -> str:      # Mathematical Sans-Serif Bold
    return _style(t, 0x1D5D4, 0x1D5EE, 0x1D7EC)


def _italic(t: str) -> str:    # Mathematical Sans-Serif Italic (no italic digits exist)
    return _style(t, 0x1D608, 0x1D622, None)


def _mono(t: str) -> str:      # Mathematical Monospace
    return _style(t, 0x1D670, 0x1D68A, 0x1D7F6)


def to_facebook(text: str, shorten=lambda u: u) -> str:
    """Telegram HTML -> Facebook text: styled Unicode for bold/italic/code, links as short URLs.

    Facebook posts cannot carry HTML or clickable anchor text, so this keeps the same look as far as possible.
    """
    text = re.sub(r'<a href="([^"]+)">[^<]*</a>', lambda m: "🔗 " + shorten(html.unescape(m.group(1))), text)
    for tag, fn in (("b", _bold), ("i", _italic), ("code", _mono)):
        text = re.sub(rf"<{tag}>(.*?)</{tag}>", lambda m, fn=fn: fn(html.unescape(m.group(1))), text, flags=re.S)
    text = re.sub(r"<[^>]+>", "", text)
    return html.unescape(text)


def _money(x: float) -> str:
    return f"{'+' if x >= 0 else '-'}${abs(x):,.2f}"


def _duration(minutes: float | None) -> str:
    if minutes is None:
        return "n/a"
    m = int(round(minutes))
    return f"{m}m" if m < 60 else f"{m // 60}h {m % 60}m"


def outcome(pnl: float, r: float | None) -> str:
    if r is not None and abs(r) < 0.1:
        return "BE"
    return "WIN" if pnl > 0 else "LOSS"


def news_post(date_label: str, sections: Sequence[tuple[str, Sequence[Mapping[str, str]]]]) -> str:
    """sections: [(market_key, [{title, summary, link, source}, ...]), ...] -> 2 markets, 2 headlines each."""
    out = [f"📰 <b>Market News</b> · <i>{esc(date_label)}</i>", ""]
    for market, items in sections:
        out.append(f"<b>{esc(MARKET_TITLES.get(market, market.upper()))}</b>")
        out.append("")
        for n, it in enumerate(items, 1):
            out.append(f"<b>{n}. {esc(it['title'])}</b>")
            out.append(esc(it["summary"]))
            link = html.escape(it["link"], quote=True)
            out.append(f"↳ <i>{esc(it.get('source', ''))}</i> · <a href=\"{link}\">Read</a>")
            out.append("")
    out.append(f"<i>{DISCLAIMER_NEWS}</i>")
    return "\n".join(out)


def trade_open_post(symbol: str, side: str, entry: float, sl: float, tp: float, rr: float,
                    detail: str, news_bias: str) -> str:
    icon = "🟢" if side == "long" else "🔴"
    return "\n".join([
        f"{icon} <b>{side.upper()} · {esc(symbol)}</b> @ {code(price(entry))}",
        f"• <b>SL:</b> {code(price(sl))}  |  <b>TP:</b> {code(price(tp))}  |  <b>RR:</b> {rr:.1f}",
        f"• <b>Setup:</b> {code(detail)}  |  <b>News:</b> {esc((news_bias or 'n/a').capitalize())}",
    ])


def trade_closed_post(t: Mapping) -> str:
    res = outcome(t["pnl_abs"], t["r_multiple"])
    icon = {"WIN": "✅", "LOSS": "❌", "BE": "⚪"}[res]
    tag = TAG_LABELS.get(t["strategy_tag"], str(t["strategy_tag"]).upper())
    return "\n".join([
        f"{icon} <b>CLOSED ({res}) · {esc(t['symbol'])} {t['side'].upper()}</b>",
        f"• <b>P&amp;L:</b> {code(_money(t['pnl_abs']))} ({code(f'{t['r_multiple']:+.2f}R')})",
        f"• <b>Entry → Exit:</b> {code(price(t['entry_price']))} → {code(price(t['exit_price']))}",
        f"• <b>Levels:</b> SL {code(price(t['sl_price']))} · TP {code(price(t['tp_price']))}",
        f"• <b>Setup:</b> {code(t['setup_detail'])} ({esc(tag)}) · <b>News:</b> "
        f"{esc((t['news_bias'] or 'n/a').capitalize())} · <b>Dur:</b> {_duration(t['duration_min'])}",
        "",
        f"<i>{DISCLAIMER_TRADE}</i>",
    ])


def recap_post(date_label: str, closed: Sequence[Mapping], open_count: int, skipped: Sequence[str],
               total_trades: int, wins: int, cum_pnl: float) -> str:
    day_pnl = sum(t["pnl_abs"] for t in closed)
    out = [f"📊 <b>Daily Recap</b> · <i>{esc(date_label)}</i>", ""]
    if closed:
        for t in closed:
            res = outcome(t["pnl_abs"], t["r_multiple"])
            icon = {"WIN": "✅", "LOSS": "❌", "BE": "⚪"}[res]
            out.append(f"• {icon} <b>{esc(t['symbol'])} {t['side'].upper()}</b> · "
                       f"{code(_money(t['pnl_abs']))} ({code(f'{t['r_multiple']:+.2f}R')})")
    else:
        out.append("No trades closed today.")
    if open_count:
        out.append(f"• Still open: <b>{open_count}</b>")
    out += ["", f"<b>Day P&amp;L:</b> {code(_money(day_pnl))}"]
    wr = f"{wins / total_trades * 100:.0f}%" if total_trades else "n/a"
    out.append(f"<b>All-time:</b> {total_trades} trades · win rate {wr} · P&amp;L {code(_money(cum_pnl))}")
    if skipped:
        out.append("<b>Skipped:</b> " + esc("; ".join(skipped)))
    out += ["", f"<i>{DISCLAIMER_TRADE}</i>"]
    return "\n".join(out)
