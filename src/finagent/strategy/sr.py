"""Support / resistance rejection setup.

Levels = clusters of swing points (>=2 touches within 0.3*ATR). Entry when the last closed candle
rejects a level with a wick (close back on the right side). SL beyond the wick, TP at the next level.
"""
from __future__ import annotations

import pandas as pd

from .indicators import Setup, atr, enforce_min_stop, swings


def cluster_levels(points: list[float], tol: float, min_touches: int = 2) -> list[float]:
    levels: list[tuple[float, int]] = []
    for p in sorted(points):
        if levels and abs(p - levels[-1][0]) <= tol:
            lvl, k = levels[-1]
            levels[-1] = ((lvl * k + p) / (k + 1), k + 1)
        else:
            levels.append((p, 1))
    return [lvl for lvl, k in levels if k >= min_touches]


def detect_sr(symbol: str, df: pd.DataFrame, bias: str, tf_entry: str, tf_htf: str, min_rr: float) -> Setup | None:
    if len(df) < 60:
        return None
    a = atr(df).iloc[-1]
    if pd.isna(a) or a <= 0:
        return None
    tol = 0.3 * a
    highs, lows = swings(df)
    # exclude the last few candles so the touching candle itself isn't what defines the level
    cutoff = len(df) - 3
    pts = [p for i, p in highs + lows if i < cutoff]
    levels = cluster_levels(pts, tol)
    if not levels:
        return None
    last = df.iloc[-1]
    entry = float(last["close"])
    body = abs(last["close"] - last["open"])
    lower_wick = min(last["open"], last["close"]) - last["low"]
    upper_wick = last["high"] - max(last["open"], last["close"])

    if bias in ("bull", "neutral"):
        for lvl in levels:
            if last["low"] <= lvl + tol and last["close"] > lvl and lower_wick > body:
                sl = enforce_min_stop(entry, float(last["low"] - 0.2 * a), "long", a)
                targets = [x for x in levels if x > entry + tol]
                if not targets:
                    continue
                st = Setup(symbol, "long", entry, sl, min(targets), "sr", "support rejection", tf_entry, tf_htf, bias,
                           level=float(lvl), level_kind="support", atr=float(a), setup_time=last["time"])
                if st.risk > 0 and st.rr >= min_rr:
                    return st
    if bias in ("bear", "neutral"):
        for lvl in levels:
            if last["high"] >= lvl - tol and last["close"] < lvl and upper_wick > body:
                sl = enforce_min_stop(entry, float(last["high"] + 0.2 * a), "short", a)
                targets = [x for x in levels if x < entry - tol]
                if not targets:
                    continue
                st = Setup(symbol, "short", entry, sl, max(targets), "sr", "resistance rejection", tf_entry, tf_htf, bias,
                           level=float(lvl), level_kind="resistance", atr=float(a), setup_time=last["time"])
                if st.risk > 0 and st.rr >= min_rr:
                    return st
    return None
