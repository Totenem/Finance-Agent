"""Market-context tags for the dataset: session, regime, BTC beta, level distances. Pure functions."""
from __future__ import annotations

from datetime import datetime

import pandas as pd

from .strategy.indicators import atr, htf_bias, swings

# UTC windows (documented in the README): asia 00-07, london 07-13, london_ny_overlap 13-16, ny 16-21, off_hours 21-24
SESSIONS = [(0, 7, "asia"), (7, 13, "london"), (13, 16, "london_ny_overlap"), (16, 21, "ny")]


def session_tag(ts: datetime) -> str:
    if ts.weekday() >= 5:
        return "weekend"
    for start, end, name in SESSIONS:
        if start <= ts.hour < end:
            return name
    return "off_hours"


def regime_tag(df: pd.DataFrame, lookback: int = 30, vol_window: int = 100) -> str:
    """trending / ranging / high_vol.

    high_vol: current ATR is in the top 15% of the last `vol_window` ATR values (news chop / expansion).
    trending: Kaufman efficiency ratio over `lookback` candles >= 0.35 (net move is large vs. path travelled).
    ranging: everything else.
    """
    if len(df) < vol_window + 30:
        return "unknown"
    a = atr(df).dropna()
    if len(a) < vol_window:
        return "unknown"
    recent = a.iloc[-vol_window:]
    if (recent < recent.iloc[-1]).mean() >= 0.85:   # strictly above 85% of recent ATR values
        return "high_vol"
    closes = df["close"].iloc[-(lookback + 1):]
    path = closes.diff().abs().sum()
    er = abs(closes.iloc[-1] - closes.iloc[0]) / path if path else 0.0
    return "trending" if er >= 0.35 else "ranging"


def btc_context(df_btc_1h: pd.DataFrame | None, side: str) -> dict:
    """What BTC is doing at entry. structure_break = BTC closed beyond its last swing AGAINST the trade side
    within the last 3 closed candles (altcoin levels tend to fail when BTC breaks structure at the same time)."""
    empty = {"btc_trend": None, "btc_ret_1h": None, "btc_structure_break": None}
    if df_btc_1h is None or len(df_btc_1h) < 60:
        return empty
    highs, lows = swings(df_btc_1h)
    closes = df_btc_1h["close"]
    recent = closes.iloc[-3:]
    brk = 0
    if side == "long" and lows:
        brk = int((recent < lows[-1][1]).any())
    elif side == "short" and highs:
        brk = int((recent > highs[-1][1]).any())
    return {
        "btc_trend": htf_bias(df_btc_1h),
        "btc_ret_1h": float((closes.iloc[-1] / closes.iloc[-2] - 1) * 100),
        "btc_structure_break": brk,
    }


def level_context(level: float | None, entry: float, atr_value: float, df_entry: pd.DataFrame,
                  news_ts: datetime | None) -> dict:
    """Distance (in ATR) from price to the S/R / swept level now and when the headline broke."""
    out = {"level_price": level, "level_dist_atr": None, "px_at_news": None, "level_dist_at_news_atr": None}
    if level is None or not atr_value:
        return out
    out["level_dist_atr"] = abs(entry - level) / atr_value
    if news_ts is not None and len(df_entry):
        ts = pd.Timestamp(news_ts)
        ts = ts.tz_localize("UTC") if ts.tzinfo is None else ts.tz_convert("UTC")
        before = df_entry[df_entry["time"] <= ts]
        if len(before) and ts - before["time"].iloc[-1] < pd.Timedelta(hours=2):
            px = float(before["close"].iloc[-1])
            out["px_at_news"] = px
            out["level_dist_at_news_atr"] = abs(px - level) / atr_value
    return out


def bps(a: float, b: float) -> float:
    """Signed basis points of a relative to b."""
    return (a - b) / b * 10_000 if b else 0.0


def build_context(setup, df_entry: pd.DataFrame, df_btc_1h: pd.DataFrame | None, now: datetime,
                  headlines: list | None = None, verdict=None) -> dict:
    """All shared dataset columns (CONTEXT_COLS) for a taken trade or a skipped setup.

    `headlines`: NewsItem list the LLM saw. `verdict`: SetupVerdict (None when the LLM was not consulted).
    Anything unavailable stays None; the weekly report counts those as data-quality gaps.
    """
    import json

    from .config import RULES_VERSION

    headlines = headlines or []
    ctx: dict = {
        "rules_version": RULES_VERSION,
        "session": session_tag(now),
        "regime": regime_tag(df_entry),
        "atr_at_entry": setup.atr or None,
        "sl_dist_pct": abs(setup.entry - setup.sl) / setup.entry * 100,
        "tp_dist_pct": abs(setup.tp - setup.entry) / setup.entry * 100,
        "headlines_json": json.dumps([
            {"title": h.title, "source": h.source, "published": h.published.isoformat(), "link": h.link}
            for h in headlines[:3]]) if headlines else None,
        "llm_sentiment": float(verdict.sentiment) if verdict is not None else None,
        "catalyst_headline": None, "catalyst_source": None, "catalyst_ts": None, "news_age_min": None,
    }
    ctx.update(btc_context(df_btc_1h, setup.side))
    news_ts = None
    idx = getattr(verdict, "catalyst_index", None) if verdict is not None else None
    if idx is not None and 0 <= idx < len(headlines[:10]):
        h = headlines[idx]
        news_ts = h.published
        ctx.update(catalyst_headline=h.title, catalyst_source=h.source, catalyst_ts=h.published.isoformat(),
                   news_age_min=max((now - h.published).total_seconds() / 60, 0.0))
    ctx.update(level_context(setup.level, setup.entry, setup.atr, df_entry, news_ts))
    ctx["level_kind"] = setup.level_kind or None
    return ctx


def compute_followups(row: dict, candles: pd.DataFrame, now: datetime) -> dict:
    """Missed-trade follow-up for one skipped signal, from 5m candles.

    Stages (each fills once): 1h -> px_1h/hyp_r_1h; 4h -> px_4h/hyp_r_4h + MFE/MAE in R over 4h;
    24h -> hyp_result (tp_first | sl_first | neither; same-candle ties resolve to SL, like replay).
    Returns only the columns that can be filled now.
    """
    t0 = pd.Timestamp(row["ts"])
    t0 = t0.tz_localize("UTC") if t0.tzinfo is None else t0.tz_convert("UTC")
    nowp = pd.Timestamp(now)
    entry, sl, tp, side = row["entry"], row["sl"], row["tp"], row["side"]
    risk = abs(entry - sl)
    if not risk or candles is None or not len(candles):
        return {}
    sign = 1 if side == "long" else -1
    step = pd.Timedelta(minutes=5)
    out: dict = {}

    def px_at(h):
        done = candles[(candles["time"] >= t0) & (candles["time"] + step <= t0 + pd.Timedelta(hours=h))]
        return None if done.empty else float(done["close"].iloc[-1])

    if not row.get("followup_1h_done") and nowp >= t0 + pd.Timedelta(hours=1):
        px = px_at(1)
        if px is not None:
            out.update(px_1h=px, hyp_r_1h=sign * (px - entry) / risk, followup_1h_done=1)
    if not row.get("followup_4h_done") and nowp >= t0 + pd.Timedelta(hours=4):
        px = px_at(4)
        win = candles[(candles["time"] >= t0) & (candles["time"] + step <= t0 + pd.Timedelta(hours=4))]
        if px is not None and not win.empty:
            hi, lo = float(win["high"].max()), float(win["low"].min())
            favour = (hi - entry) if sign == 1 else (entry - lo)
            adverse = (entry - lo) if sign == 1 else (hi - entry)
            out.update(px_4h=px, hyp_r_4h=sign * (px - entry) / risk, hyp_mfe_r=max(favour, 0) / risk,
                       hyp_mae_r=max(adverse, 0) / risk, followup_4h_done=1)
    if row.get("hyp_result") is None and nowp >= t0 + pd.Timedelta(hours=24):
        win = candles[(candles["time"] >= t0) & (candles["time"] + step <= t0 + pd.Timedelta(hours=24))]
        if not win.empty:
            result = "neither"
            for _, c in win.iterrows():
                hit_sl = c["low"] <= sl if side == "long" else c["high"] >= sl
                hit_tp = c["high"] >= tp if side == "long" else c["low"] <= tp
                if hit_sl or hit_tp:
                    result = "sl_first" if hit_sl else "tp_first"
                    break
            out["hyp_result"] = result
    return out
