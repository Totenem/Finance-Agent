"""Read-only access to the bot's SQLite dataset plus the aggregations the pages need (pure Python)."""
import sqlite3
from contextlib import closing
from datetime import datetime, timedelta, timezone

from django.conf import settings

PERIODS = {"7d": 7, "30d": 30, "90d": 90, "all": None}


class NoDatabase(Exception):
    pass


def query(sql: str, params: tuple = ()) -> list[dict]:
    try:
        conn = sqlite3.connect(f"file:{settings.DB_PATH}?mode=ro", uri=True, timeout=5)
    except sqlite3.OperationalError as exc:
        raise NoDatabase(str(exc)) from exc
    conn.row_factory = sqlite3.Row
    with closing(conn):
        try:
            return [dict(r) for r in conn.execute(sql, params)]
        except sqlite3.OperationalError as exc:   # e.g. schema not created yet
            raise NoDatabase(str(exc)) from exc


def parse_filters(get) -> dict:
    period = get.get("period", "30d")
    if period not in PERIODS:
        period = "30d"
    days = PERIODS[period]
    since = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat() if days else None
    return {"period": period, "since": since, "version": get.get("version", "")[:40]}


def closed_trades(f: dict) -> list[dict]:
    sql, p = "SELECT * FROM trades WHERE status='closed' AND mode!='backtest'", []
    if f["since"]:
        sql += " AND closed_at>=?"; p.append(f["since"])
    if f["version"]:
        sql += " AND rules_version=?"; p.append(f["version"])
    return query(sql + " ORDER BY closed_at", tuple(p))


def open_trades() -> list[dict]:
    return query("SELECT * FROM trades WHERE status='open' AND mode!='backtest' ORDER BY opened_at")


def versions() -> list[str]:
    return [r["rules_version"] for r in query(
        "SELECT DISTINCT rules_version FROM trades WHERE rules_version IS NOT NULL ORDER BY 1")]


def summary(rows: list[dict]) -> dict:
    pnl = [r["pnl_abs"] or 0.0 for r in rows]
    rs = [r["r_multiple"] for r in rows if r["r_multiple"] is not None]
    wins = [x for x in pnl if x > 0]
    losses = [x for x in pnl if x < 0]
    peak = cum = dd = 0.0
    for x in pnl:
        cum += x
        peak = max(peak, cum)
        dd = max(dd, peak - cum)
    n = len(rows)
    return {
        "n": n, "wins": len(wins), "losses": len(losses), "pnl": sum(pnl),
        "win_rate": len(wins) / n * 100 if n else None,
        "avg_r": sum(rs) / len(rs) if rs else None,
        "profit_factor": sum(wins) / -sum(losses) if losses else None,
        "max_dd": dd,
    }


def group(rows: list[dict], key) -> list[dict]:
    buckets: dict = {}
    for r in rows:
        buckets.setdefault(key(r) or "n/a", []).append(r)
    out = [{"key": k, **summary(v)} for k, v in buckets.items()]
    return sorted(out, key=lambda x: -x["n"])


def sentiment_bucket(r: dict) -> str:
    s = r.get("llm_sentiment")
    if s is None:
        return "n/a"
    return "bearish (< -0.33)" if s < -0.33 else "bullish (> 0.33)" if s > 0.33 else "neutral"


def equity_series(rows: list[dict]) -> tuple[list, list]:
    cum, labels, values = 0.0, [], []
    for r in rows:
        cum += r["pnl_abs"] or 0.0
        labels.append((r["closed_at"] or "")[:16].replace("T", " "))
        values.append(round(cum, 2))
    return labels, values


def daily_pnl(rows: list[dict]) -> tuple[list, list]:
    days: dict = {}
    for r in rows:
        d = r["closed_day"] or (r["closed_at"] or "")[:10]
        days[d] = days.get(d, 0.0) + (r["pnl_abs"] or 0.0)
    keys = sorted(days)
    return keys, [round(days[k], 2) for k in keys]


def missed(f: dict) -> dict:
    sql, p = "SELECT * FROM signals WHERE decision!='taken'", []
    if f["since"]:
        sql += " AND ts>=?"; p.append(f["since"])
    if f["version"]:
        sql += " AND rules_version=?"; p.append(f["version"])
    rows = query(sql + " ORDER BY ts DESC", tuple(p))
    by: dict = {}
    for r in rows:
        by.setdefault(r["decision"], []).append(r)
    table = []
    for dec, rs in by.items():
        r4 = [x["hyp_r_4h"] for x in rs if x.get("hyp_r_4h") is not None]
        tp = sum(1 for x in rs if x.get("hyp_result") == "tp_first")
        sl = sum(1 for x in rs if x.get("hyp_result") == "sl_first")
        table.append({"decision": dec, "n": len(rs), "followed": len(r4),
                      "avg_r4": sum(r4) / len(r4) if r4 else None,
                      "tp": tp, "sl": sl, "tp_rate": tp / (tp + sl) * 100 if tp + sl else None})
    return {"table": sorted(table, key=lambda x: -x["n"]), "recent": rows[:100]}
