from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from datetime import datetime


@dataclass
class OpenPosition:
    trade_id: str
    symbol: str
    side: str
    size: float
    entry: float
    sl: float
    tp: float
    opened_at: datetime


@dataclass
class ClosedFill:
    trade_id: str
    exit_price: float
    exit_reason: str      # tp | sl | manual
    closed_at: datetime
    fees: float = 0.0


class Broker(ABC):
    name = "base"

    @abstractmethod
    def equity(self) -> float: ...

    @abstractmethod
    def open(self, symbol: str, side: str, size: float, entry: float, sl: float, tp: float,
             trade_id: str) -> OpenPosition: ...

    @abstractmethod
    def poll_closed(self, positions: list[OpenPosition]) -> list[ClosedFill]:
        """Return fills for any of `positions` that have closed (SL/TP hit)."""
