"""Smart-money-concepts setup: liquidity sweep + displacement (+ fair value gap bonus).

Evaluated on the last CLOSED candle of the entry timeframe. Deterministic and unit-tested.
Long: price sweeps a swing low (wick below, close back above), then displaces up.
Short: mirror image on a swing high. Target is the nearest opposing swing (liquidity).
"""
from __future__ import annotations

import pandas as pd

from .indicators import Setup, atr, enforce_min_stop, swings

LOOKBACK_SWEEP = 6   # sweep must be within the last N candles
FVG_LOOKBACK = 10


def _has_fvg(df: pd.DataFrame, side: str) -> bool:
    start = max(0, len(df) - FVG_LOOKBACK)
    for i in range(start + 2, len(df)):
        c1, c3 = df.iloc[i - 2], df.iloc[i]
        if side == "long" and c1["high"] < c3["low"]:
            return True
        if side == "short" and c1["low"] > c3["high"]:
            return True
    return False


def detect_smc(symbol: str, df: pd.DataFrame, bias: str, tf_entry: str, tf_htf: str, min_rr: float) -> Setup | None:
    if len(df) < 60:
        return None
    a = atr(df).iloc[-1]
    if pd.isna(a) or a <= 0:
        return None
    highs, lows = swings(df)
    last = df.iloc[-1]
    n = len(df)
    entry = float(last["close"])

    # LONG: sweep of a swing low
    if bias in ("bull", "neutral"):
        for s in range(n - LOOKBACK_SWEEP, n):
            candle = df.iloc[s]
            prior = [p for i, p in lows if i < s - 1 and p < entry]
            if not prior:
                continue
            level = prior[-1]
            if candle["low"] < level < candle["close"]:  # swept and reclaimed
                body_after = df["close"].iloc[s:].max() - level
                if body_after < 0.8 * a or last["close"] <= candle["high"] - 0.5 * a:
                    continue
                sl = enforce_min_stop(entry, float(df["low"].iloc[s:].min() - 0.1 * a), "long", a)
                targets = [p for _, p in highs if p > entry]
                if not targets:
                    continue
                st = Setup(symbol, "long", entry, sl, min(targets), "smc",
                           "sweep+displacement" + ("+fvg" if _has_fvg(df, "long") else ""), tf_entry, tf_htf, bias,
                           level=float(level), level_kind="swept_low", atr=float(a), setup_time=candle["time"])
                if st.risk > 0 and st.rr >= min_rr:
                    return st

    # SHORT: sweep of a swing high
    if bias in ("bear", "neutral"):
        for s in range(n - LOOKBACK_SWEEP, n):
            candle = df.iloc[s]
            prior = [p for i, p in highs if i < s - 1 and p > entry]
            if not prior:
                continue
            level = prior[-1]
            if candle["high"] > level > candle["close"]:
                body_after = level - df["close"].iloc[s:].min()
                if body_after < 0.8 * a or last["close"] >= candle["low"] + 0.5 * a:
                    continue
                sl = enforce_min_stop(entry, float(df["high"].iloc[s:].max() + 0.1 * a), "short", a)
                targets = [p for _, p in lows if p < entry]
                if not targets:
                    continue
                st = Setup(symbol, "short", entry, sl, max(targets), "smc",
                           "sweep+displacement" + ("+fvg" if _has_fvg(df, "short") else ""), tf_entry, tf_htf, bias,
                           level=float(level), level_kind="swept_high", atr=float(a), setup_time=candle["time"])
                if st.risk > 0 and st.rr >= min_rr:
                    return st
    return None
