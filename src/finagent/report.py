"""Weekly / monthly markdown report built from the dataset. Private: written to ./reports, never posted publicly."""
from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timedelta
from pathlib import Path
from typing import Callable, Iterable
from zoneinfo import ZoneInfo

from .publish.formatter import outcome
from .store.db import Store

MIN_SAMPLE_NOTE = 20  # below this many trades, conclusions are noise


def _money(x: float) -> str:
    return f"{'+' if x >= 0 else '-'}${abs(x):,.2f}"


def _avg(xs: Iterable[float | None]) -> float | None:
    v = [x for x in xs if x is not None]
    return sum(v) / len(v) if v else None


def _f(x: float | None, spec: str = ".2f", suffix: str = "") -> str:
    return "n/a" if x is None else f"{x:{spec}}{suffix}"


def _table(headers: list[str], rows: list[list[str]]) -> str:
    if not rows:
        return "_no data_\n"
    out = ["| " + " | ".join(headers) + " |", "|" + "|".join("---" for _ in headers) + "|"]
    out += ["| " + " | ".join(r) + " |" for r in rows]
    return "\n".join(out) + "\n"


def _group(trades: list[dict], key: Callable[[dict], str]) -> list[list[str]]:
    groups: dict[str, list[dict]] = defaultdict(list)
    for t in trades:
        groups[key(t) or "n/a"].append(t)
    rows = []
    for name, ts in sorted(groups.items(), key=lambda kv: -len(kv[1])):
        wins = sum(outcome(t["pnl_abs"], t["r_multiple"]) == "WIN" for t in ts)
        rows.append([name, str(len(ts)), f"{wins / len(ts) * 100:.0f}%",
                     _money(sum(t["pnl_abs"] for t in ts)), _f(_avg(t["r_multiple"] for t in ts), "+.2f", "R")])
    return rows


def _sentiment_bucket(t: dict) -> str:
    s = t.get("llm_sentiment")
    if s is None:
        return "n/a"
    return "bullish (>0.33)" if s > 0.33 else "bearish (<-0.33)" if s < -0.33 else "neutral"


def max_drawdown(trades: list[dict]) -> float:
    """Largest peak-to-trough drop of cumulative closed P&L ($)."""
    peak = cum = dd = 0.0
    for t in sorted(trades, key=lambda x: x["closed_at"] or ""):
        cum += t["pnl_abs"]
        peak = max(peak, cum)
        dd = max(dd, peak - cum)
    return dd


def window_days(now: datetime, tz: str, period: str) -> tuple[str, str, str]:
    """(since_day, until_day, file_stem) in local days. week = last 7 days incl. today; month = last 30."""
    local = now.astimezone(ZoneInfo(tz))
    days = 7 if period == "week" else 30
    since = (local - timedelta(days=days - 1)).date()
    stem = f"{local.isocalendar().year}-W{local.isocalendar().week:02d}" if period == "week" else local.strftime("%Y-%m")
    return since.isoformat(), local.date().isoformat(), stem


def build_report(store: Store, tz: str, now: datetime, period: str = "week") -> tuple[str, dict, str]:
    """Returns (markdown, headline numbers, file stem)."""
    since, until, stem = window_days(now, tz, period)
    trades = [dict(r) for r in store.query(
        "SELECT * FROM trades WHERE status='closed' AND mode!='backtest' AND closed_day>=? AND closed_day<=?",
        (since, until))]
    since_ts = datetime.fromisoformat(since).replace(tzinfo=ZoneInfo(tz)).astimezone(ZoneInfo("UTC")).isoformat()
    signals = [dict(r) for r in store.query("SELECT * FROM signals WHERE ts>=?", (since_ts,))]
    missed = [s for s in signals if s["decision"] != "taken" and s.get("side")]

    n = len(trades)
    res = [outcome(t["pnl_abs"], t["r_multiple"]) for t in trades]
    wins, losses, be = res.count("WIN"), res.count("LOSS"), res.count("BE")
    pnl = sum(t["pnl_abs"] for t in trades)
    gross_win = sum(t["pnl_abs"] for t in trades if t["pnl_abs"] > 0)
    gross_loss = -sum(t["pnl_abs"] for t in trades if t["pnl_abs"] < 0)
    avg_r = _avg(t["r_multiple"] for t in trades)
    head = {"trades": n, "wins": wins, "pnl": pnl, "avg_r": avg_r, "missed": len(missed),
            "win_rate": wins / n * 100 if n else None}

    versions = sorted({t["rules_version"] or "unversioned" for t in trades} |
                      {s["rules_version"] or "unversioned" for s in signals})
    md = [f"# Finance-Agent report: {period} {since} → {until}", "",
          f"_Generated {now.astimezone(ZoneInfo(tz)).strftime('%Y-%m-%d %H:%M %Z')} · rules_version: "
          f"{', '.join(versions) or 'n/a'} · demo/paper data, private_", ""]
    if len(versions) > 1:
        md += ["> ⚠️ **More than one rules_version in this window.** Do not compare or aggregate across versions "
               "in an audit; split the data first.", ""]
    if n < MIN_SAMPLE_NOTE:
        md += [f"> Only {n} closed trades in this window (< {MIN_SAMPLE_NOTE}). Treat every breakdown below as noise, "
               "not evidence.", ""]

    md += ["## Summary", "", _table(["Trades", "W/L/BE", "Win rate", "Net P&L", "Avg R (expectancy)", "Profit factor",
                                    "Max drawdown"], [[
        str(n), f"{wins}/{losses}/{be}", _f(head["win_rate"], ".0f", "%"), _money(pnl), _f(avg_r, "+.2f", "R"),
        _f(gross_win / gross_loss if gross_loss else None), _money(-max_drawdown(trades))]])]

    md += ["## Breakdowns", "", "Columns: group · trades · win rate · P&L · avg R", ""]
    hdr = ["Group", "Trades", "Win rate", "P&L", "Avg R"]
    for title, fn in (("By symbol", lambda t: t["symbol"]), ("By strategy", lambda t: t["strategy_tag"]),
                      ("By session", lambda t: t["session"]), ("By regime", lambda t: t["regime"]),
                      ("By LLM news bias", lambda t: t["news_bias"]), ("By LLM sentiment", _sentiment_bucket),
                      ("By BTC structure break at entry", lambda t: {1: "BTC broke against", 0: "BTC fine"}.get(
                          t["btc_structure_break"], "n/a")),
                      ("By exit reason", lambda t: t["exit_reason"])):
        md += [f"### {title}", "", _table(hdr, _group(trades, fn))]

    risk_total = sum(t["risk_amount"] or 0 for t in trades)
    fees_total = sum(t["fees"] or 0 for t in trades)
    md += ["## Execution quality", "", _table(["Avg entry slippage", "Avg exit slippage", "Avg spread at entry",
                                               "Fees paid", "Fees / risked"], [[
        _f(_avg(t["slippage_bps"] for t in trades), ".1f", " bps"),
        _f(_avg(t["exit_slippage_bps"] for t in trades), ".1f", " bps"),
        _f(_avg(t["spread_bps_entry"] for t in trades), ".1f", " bps"),
        _money(-fees_total), _f(fees_total / risk_total * 100 if risk_total else None, ".1f", "%")]]),
        "_Positive slippage = worse than planned._", ""]

    md += ["## Missed trades (skipped setups, hypothetical outcome)", "",
           f"{len(missed)} skipped setups. Hypothetical entry = the setup's entry; R measured against its stop; "
           "taken-trade average R for comparison: " + _f(avg_r, "+.2f", "R") + ".", ""]
    by_reason: dict[str, list[dict]] = defaultdict(list)
    for s in missed:
        by_reason[s["decision"]].append(s)
    rows = []
    for reason, ss in sorted(by_reason.items(), key=lambda kv: -len(kv[1])):
        done4 = [s for s in ss if s["hyp_r_4h"] is not None]
        res_counts = [s["hyp_result"] for s in ss if s["hyp_result"]]
        rows.append([reason, str(len(ss)), str(len(done4)), _f(_avg(s["hyp_r_1h"] for s in ss), "+.2f", "R"),
                     _f(_avg(s["hyp_r_4h"] for s in ss), "+.2f", "R"),
                     f"{sum(s['hyp_r_4h'] > 0 for s in done4) / len(done4) * 100:.0f}%" if done4 else "n/a",
                     f"{res_counts.count('tp_first')}/{res_counts.count('sl_first')}/{res_counts.count('neither')}"])
    md += [_table(["Skip reason", "Setups", "4h done", "Avg R @1h", "Avg R @4h", "Up @4h", "TP/SL/neither (24h)"], rows),
           "_If a skip reason shows a clearly positive hypothetical R over a decent sample, that filter is leaking edge._", ""]

    md += ["## Worst 3 trades", ""]
    for t in sorted(trades, key=lambda x: x["pnl_abs"])[:3]:
        md.append(f"- **{t['symbol']} {t['side']}** {_money(t['pnl_abs'])} ({_f(t['r_multiple'], '+.2f', 'R')}) · "
                  f"{t['session'] or 'n/a'} · {t['regime'] or 'n/a'} · setup `{t['setup_detail']}` · "
                  f"catalyst: {t['catalyst_headline'] or 'none logged'}")
    if not trades:
        md.append("_no closed trades_")
    md.append("")

    checks = ["catalyst_headline", "llm_sentiment", "session", "regime", "level_price", "btc_trend",
              "slippage_bps", "spread_bps_entry", "mae", "mfe"]
    md += ["## Data quality", "", "Closed trades missing each field (a high count means logging is broken):", ""]
    md += [_table(["Field", "Missing", "Of"], [[c, str(sum(t[c] is None for t in trades)), str(n)] for c in checks]),
           f"Skipped setups still waiting for follow-up data: "
           f"{sum(1 for s in missed if s['hyp_r_4h'] is None)} of {len(missed)}.", ""]
    return "\n".join(md), head, stem


def write_report(store: Store, tz: str, now: datetime, out_dir: str, period: str = "week") -> tuple[Path, dict]:
    md, head, stem = build_report(store, tz, now, period)
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    path = out / f"{stem}.md"
    path.write_text(md, encoding="utf-8")
    return path, head
