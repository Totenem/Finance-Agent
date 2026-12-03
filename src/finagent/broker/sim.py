"""Local simulated broker: fills at entry, closes when a candle touches SL/TP. No account needed."""
from __future__ import annotations

from datetime import datetime, timezone

import pandas as pd

from .base import Broker, ClosedFill, OpenPosition

FEE_RATE = 0.0004  # per side, approximate taker fee


class SimBroker(Broker):
    name = "sim"

    def __init__(self, equity: float = 10000.0):
        self._equity = equity

    def equity(self) -> float:
        return self._equity

    def open(self, symbol, side, size, entry, sl, tp, trade_id) -> OpenPosition:
        return OpenPosition(trade_id, symbol, side, size, entry, sl, tp, datetime.now(timezone.utc))

    def check_candles(self, pos: OpenPosition, candles: pd.DataFrame) -> ClosedFill | None:
        """Walk candles after open. If SL and TP are both hit in one candle, assume SL first (conservative)."""
        for _, c in candles.iterrows():
            t = c["time"].to_pydatetime()
            if t < pos.opened_at.replace(microsecond=0):
                continue
            hit_sl = c["low"] <= pos.sl if pos.side == "long" else c["high"] >= pos.sl
            hit_tp = c["high"] >= pos.tp if pos.side == "long" else c["low"] <= pos.tp
            if hit_sl or hit_tp:
                px, why = (pos.sl, "sl") if hit_sl else (pos.tp, "tp")
                fees = (pos.entry + px) * pos.size * FEE_RATE
                return ClosedFill(pos.trade_id, px, why, t, fees)
        return None

    def poll_closed(self, positions: list[OpenPosition]) -> list[ClosedFill]:
        return []  # driven by check_candles in the scheduler/replay
