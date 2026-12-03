"""Dashboard numbers (today / week / month / all-time) from the trades dataset."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from .publish.formatter import _money, code, esc, outcome
from .store.db import Store


@dataclass
class PeriodStats:
    label: str
    trades: int = 0
    wins: int = 0
    losses: int = 0
    breakeven: int = 0
    pnl: float = 0.0
    avg_r: float = 0.0

    @property
    def win_rate(self) -> float | None:
        return self.wins / self.trades * 100 if self.trades else None


def period_stats(store: Store, label: str, since_day: str | None) -> PeriodStats:
    sql = "SELECT pnl_abs, r_multiple FROM trades WHERE status='closed'"
    params: tuple = ()
    if since_day:
        sql += " AND closed_day>=?"
        params = (since_day,)
    rows = store.query(sql, params)
    ps = PeriodStats(label)
    rs: list[float] = []
    for r in rows:
        res = outcome(r["pnl_abs"], r["r_multiple"])
        ps.trades += 1
        ps.wins += res == "WIN"
        ps.losses += res == "LOSS"
        ps.breakeven += res == "BE"
        ps.pnl += r["pnl_abs"]
        rs.append(r["r_multiple"] or 0.0)
    ps.avg_r = sum(rs) / len(rs) if rs else 0.0
    return ps


def period_starts(now: datetime, tz: str) -> dict[str, str | None]:
    d = now.astimezone(ZoneInfo(tz)).date()
    return {
        "today": d.isoformat(),
        "week": (d - timedelta(days=d.weekday())).isoformat(),   # Monday
        "month": d.replace(day=1).isoformat(),
        "all": None,
    }


TITLES = {"today": "TODAY", "week": "THIS WEEK (Mon–today)", "month": "THIS MONTH", "all": "ALL-TIME"}


def _block(ps: PeriodStats, title: str) -> str:
    wr = f"{ps.win_rate:.0f}%" if ps.win_rate is not None else "n/a"
    return "\n".join([
        f"<b>{esc(title)}</b>",
        f"Trades <b>{ps.trades}</b> · W/L/BE <b>{ps.wins}/{ps.losses}/{ps.breakeven}</b> · Win rate <b>{wr}</b>",
        f"P&amp;L {code(_money(ps.pnl))} · Avg {code(f'{ps.avg_r:+.2f}R')}",
    ])


def dashboard_html(store: Store, tz: str, now: datetime, equity: float,
                   periods: tuple[str, ...] = ("today", "week", "month", "all")) -> str:
    starts = period_starts(now, tz)
    label = now.astimezone(ZoneInfo(tz)).strftime("%a, %b %d, %Y")
    open_n = store.query("SELECT COUNT(*) AS n FROM trades WHERE status='open'")[0]["n"]
    parts = [f"📊 <b>Dashboard</b> · <i>{esc(label)}</i>", ""]
    for p in periods:
        parts += [_block(period_stats(store, p, starts[p]), TITLES[p]), ""]
    parts.append(f"Open positions: <b>{open_n}</b> · Equity: {code(f'${equity:,.2f}')}")
    return "\n".join(parts)
