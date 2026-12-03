"""Risk gate. The LLM can never bypass this layer."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from ..broker.sim import FEE_RATE
from ..config import Settings
from ..store.db import Store
from ..strategy.indicators import Setup


MAX_FEE_R = 0.2  # round-trip fees may not exceed this fraction of the risked amount


def local_day(ts: datetime, tz: str) -> str:
    return ts.astimezone(ZoneInfo(tz)).strftime("%Y-%m-%d")


@dataclass
class RiskDecision:
    allowed: bool
    reason: str = ""
    size: float = 0.0
    risk_amount: float = 0.0


def position_size(equity: float, risk_pct: float, entry: float, sl: float) -> tuple[float, float]:
    """Units sized so that hitting the stop loses risk_pct of equity. Returns (size, risk_amount)."""
    risk_amount = equity * risk_pct / 100.0
    dist = abs(entry - sl)
    return (risk_amount / dist if dist > 0 else 0.0), risk_amount


class RiskManager:
    def __init__(self, settings: Settings, store: Store):
        self.s = settings
        self.store = store

    def kill_switch_on(self) -> bool:
        return self.store.get_kv("kill_switch", "0") == "1"

    def day_key(self, now: datetime | None = None) -> str:
        return local_day(now or datetime.now(timezone.utc), self.s.timezone)

    def traded_today(self, symbol: str, now: datetime | None = None) -> bool:
        rows = self.store.query("SELECT 1 FROM trades WHERE symbol=? AND day=?", (symbol, self.day_key(now)))
        return bool(rows)

    def daily_pnl_pct(self, equity: float, now: datetime | None = None) -> float:
        rows = self.store.query(
            "SELECT COALESCE(SUM(pnl_abs),0) AS p FROM trades WHERE status='closed' AND closed_day=?",
            (self.day_key(now),),
        )
        return rows[0]["p"] / equity * 100.0 if equity else 0.0

    def check(self, setup: Setup, equity: float, now: datetime | None = None) -> RiskDecision:
        if self.s.mode == "live" and not self.s.live_unlocked:
            return RiskDecision(False, "live mode locked (LIVE_CONFIRM not set)")
        if self.kill_switch_on():
            return RiskDecision(False, "kill switch on")
        if self.traded_today(setup.symbol, now):
            return RiskDecision(False, "already traded this symbol today")
        if self.daily_pnl_pct(equity, now) <= -self.s.daily_loss_cap_pct:
            return RiskDecision(False, "daily loss cap reached")
        if setup.rr < self.s.min_rr:
            return RiskDecision(False, f"rr {setup.rr:.2f} below min {self.s.min_rr}")
        fee_r = 2 * FEE_RATE * setup.entry / setup.risk if setup.risk else float("inf")
        if fee_r > MAX_FEE_R:
            return RiskDecision(False, f"stop too tight: fees would cost {fee_r:.2f}R (max {MAX_FEE_R})")
        size, risk_amount = position_size(equity, self.s.risk_pct, setup.entry, setup.sl)
        if size <= 0:
            return RiskDecision(False, "invalid stop distance")
        return RiskDecision(True, "ok", size, risk_amount)
