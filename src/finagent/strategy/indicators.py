"""Pure-pandas indicators and swing detection (no TA library needed)."""
from __future__ import annotations

from dataclasses import dataclass

import pandas as pd


def atr(df: pd.DataFrame, n: int = 14) -> pd.Series:
    prev_close = df["close"].shift(1)
    tr = pd.concat(
        [df["high"] - df["low"], (df["high"] - prev_close).abs(), (df["low"] - prev_close).abs()], axis=1
    ).max(axis=1)
    return tr.rolling(n, min_periods=n).mean()


def ema(s: pd.Series, n: int) -> pd.Series:
    return s.ewm(span=n, adjust=False).mean()


def htf_bias(df: pd.DataFrame) -> str:
    """bull / bear / neutral from price vs EMA50 and EMA50 slope on the higher timeframe."""
    if len(df) < 60:
        return "neutral"
    e = ema(df["close"], 50)
    last, slope = df["close"].iloc[-1], e.iloc[-1] - e.iloc[-6]
    if last > e.iloc[-1] and slope > 0:
        return "bull"
    if last < e.iloc[-1] and slope < 0:
        return "bear"
    return "neutral"


MIN_STOP_ATR = 1.0  # stops tighter than this get eaten by fees/noise (replay showed -3R losses)


def enforce_min_stop(entry: float, sl: float, side: str, atr_value: float, mult: float = MIN_STOP_ATR) -> float:
    """Widen the stop to at least mult*ATR from entry; never tighten it."""
    min_dist = mult * atr_value
    if abs(entry - sl) >= min_dist:
        return sl
    return entry - min_dist if side == "long" else entry + min_dist


def swings(df: pd.DataFrame, left: int = 3, right: int = 3) -> tuple[list[tuple[int, float]], list[tuple[int, float]]]:
    """Confirmed swing highs and lows as (index, price). Needs `right` candles after the pivot."""
    highs, lows = [], []
    h, lo = df["high"].values, df["low"].values
    for i in range(left, len(df) - right):
        # left side tolerates ties (>=), right side is strict: a tied plateau yields one pivot (its last candle)
        if h[i] >= max(h[i - left : i]) and h[i] > max(h[i + 1 : i + right + 1]):
            highs.append((i, float(h[i])))
        if lo[i] <= min(lo[i - left : i]) and lo[i] < min(lo[i + 1 : i + right + 1]):
            lows.append((i, float(lo[i])))
    return highs, lows


@dataclass
class Setup:
    symbol: str
    side: str            # long | short
    entry: float
    sl: float
    tp: float
    tag: str             # smc | sr | combo
    detail: str
    tf_entry: str
    tf_htf: str
    htf_bias: str
    level: float | None = None       # swept swing (smc) or rejected S/R level (sr)
    level_kind: str = ""             # swept_low | swept_high | support | resistance
    atr: float = 0.0
    setup_time: object = None        # timestamp of the sweep / rejection candle (dedupe key)

    @property
    def setup_key(self) -> str:
        """Stable id so one setup is evaluated and logged once, not every hour it stays visible."""
        t = self.setup_time.isoformat() if hasattr(self.setup_time, "isoformat") else str(self.setup_time)
        return f"{self.symbol}|{self.side}|{self.tf_entry}|{self.level_kind}|{t}"

    @property
    def risk(self) -> float:
        return abs(self.entry - self.sl)

    @property
    def rr(self) -> float:
        return abs(self.tp - self.entry) / self.risk if self.risk else 0.0
