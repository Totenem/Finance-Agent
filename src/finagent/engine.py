"""Jobs that tie everything together: news posts, trade scan, trade monitor, recap, heartbeat."""
from __future__ import annotations

import logging
import sqlite3
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pandas as pd

from .broker.base import Broker, ClosedFill, OpenPosition
from .broker.binance_testnet import BinanceTestnet
from .broker.sim import SimBroker
from .config import SYMBOL_MARKET, TRADE_SYMBOLS, Settings
from .context import bps, build_context, compute_followups
from .ingest.candles_binance import drop_unclosed, fetch_klines
from .ingest.news import NewsItem, digest_hash, fetch_news
from .llm.client import LLMClient, LLMError
from .llm.prompts import SYSTEM_FILTER, SYSTEM_SUMMARY, filter_prompt, summary_prompt
from .llm.schemas import HeadlineSummaries, SetupVerdict
from .logging_setup import log_error
from .publish import formatter
from .publish.dispatcher import Dispatcher
from .report import write_report
from .risk.manager import RiskManager, local_day
from .sessions import flatten_in_window, kill_zone, parse_times, parse_zones
from .publish.telegram import COMMANDS
from .stats import dashboard_html
from .store.db import SIGNAL_COLS, TRADE_COLS, Store
from .strategy.indicators import Setup
from .strategy.setup import find_setup

log = logging.getLogger(__name__)

NEWS_SLOTS = [("forex", "stocks"), ("crypto", "gold")]
NEWS_MARKET_FOR_SYMBOL = {"XAUUSDT": "gold", "BTCUSDT": "crypto", "ETHUSDT": "crypto", "SOLUSDT": "crypto"}
MIN_CONFIDENCE = 0.5


def now_utc() -> datetime:
    return datetime.now(timezone.utc)


class Engine:
    def __init__(self, s: Settings, store: Store, broker: Broker, llm: LLMClient, dispatcher: Dispatcher):
        self.s, self.store, self.broker, self.llm, self.d = s, store, broker, llm, dispatcher
        self.risk = RiskManager(s, store)

    # ---------- helpers ----------
    def day(self, ts: datetime | None = None) -> str:
        return local_day(ts or now_utc(), self.s.timezone)

    def equity(self) -> float:
        if isinstance(self.broker, SimBroker):
            p = self.store.query("SELECT COALESCE(SUM(pnl_abs),0) AS p FROM trades WHERE status='closed'")[0]["p"]
            return self.s.start_equity + p
        return self.broker.equity()

    def _signal(self, setup: Setup | None, symbol: str, decision: str, reason: str = "",
                verdict: SetupVerdict | None = None, model: str = "", ctx: dict | None = None) -> None:
        """One row per evaluated setup (taken or skipped). Deduped on setup_key via a unique index."""
        row = {"ts": now_utc().isoformat(), "symbol": symbol, "decision": decision, "reason": reason[:300]}
        if setup:
            row.update(side=setup.side, strategy_tag=setup.tag, setup_detail=setup.detail, entry=setup.entry,
                       sl=setup.sl, tp=setup.tp, rr=setup.rr, setup_key=setup.setup_key,
                       setup_time=str(getattr(setup.setup_time, "isoformat", lambda: setup.setup_time)()))
        if verdict:
            row.update(llm_model=model, llm_confidence=verdict.confidence, news_bias=verdict.news_bias)
        if ctx:
            row.update({k: v for k, v in ctx.items() if k in SIGNAL_COLS})
        try:
            self.store.insert("signals", row)
        except sqlite3.IntegrityError:
            log.info("signal already logged for %s", row.get("setup_key"))

    # ---------- news ----------
    def news_job(self, slot: int) -> None:
        markets = NEWS_SLOTS[slot]
        day = self.day()
        used_key = f"news_used:{day}"
        used = set((self.store.get_kv(used_key, "") or "").split(",")) - {""}
        picked: list[tuple[str, list[NewsItem]]] = []
        for m in markets:
            fresh = [i for i in fetch_news(m) if i.key not in used][:2]
            if len(fresh) < 2:
                log.warning("news market=%s has only %d fresh headlines", m, len(fresh))
            if fresh:
                picked.append((m, fresh))
                used.update(i.key for i in fresh)
        if not picked:
            self.d.alert(f"news post {slot + 1}: no headlines available for {', '.join(markets)}")
            return
        flat = [i for _, items in picked for i in items]
        summaries = {i: (it.summary[:160] or it.title) for i, it in enumerate(flat)}
        try:
            res, _ = self.llm.ask("news_summary", SYSTEM_SUMMARY, summary_prompt(flat), HeadlineSummaries)
            for x in res.items:
                if 0 <= x.index < len(flat) and x.summary.strip():
                    summaries[x.index] = x.summary.strip()[:200]
        except LLMError as exc:
            log.warning("summary LLM failed, using feed text: %s", exc)
        sections, n = [], 0
        for m, items in picked:
            rows = []
            for it in items:
                rows.append({"title": it.title, "summary": summaries[n], "link": it.link, "source": it.source})
                n += 1
            sections.append((m, rows))
        label = now_utc().astimezone(ZoneInfo(self.s.timezone)).strftime("%a %b %d, %Y")
        self.store.set_kv(used_key, ",".join(used))
        self.d.publish("news", f"news:{day}:{slot}", formatter.news_post(label, sections))

    # ---------- trading ----------
    def scan_job(self) -> None:
        try:  # BTC context (beta check) is fetched once per scan and shared by all symbols
            btc_df = drop_unclosed(fetch_klines("BTCUSDT", "1h", 300), 60)
        except Exception as exc:
            log.warning("BTC context unavailable: %s", type(exc).__name__)
            btc_df = None
        for sym in TRADE_SYMBOLS:
            try:
                self._scan_symbol(sym, btc_df)
            except Exception as exc:
                eid = log_error(log, f"scan {sym}", exc)
                self.d.alert(f"scan {sym} failed [{eid}]")

    def _scan_symbol(self, sym: str, btc_df: pd.DataFrame | None = None) -> None:
        df1 = drop_unclosed(fetch_klines(sym, "1h", 300), 60)
        df4 = drop_unclosed(fetch_klines(sym, "4h", 300), 240)
        setup = find_setup(sym, df1, df4, self.s.min_rr)
        if not setup:
            log.info("%s: no setup", sym)
            return
        key = setup.setup_key
        if self.store.query("SELECT 1 FROM signals WHERE setup_key=?", (key,)):
            return  # this exact setup was already evaluated and logged; do not re-ask the LLM every hour
        if btc_df is None and sym == "BTCUSDT":
            btc_df = df1
        now = now_utc()

        # Kill zones: entries only inside the configured NY-time windows. Still logged as a missed trade
        # (no LLM call) so the report can show whether the filter helps.
        if self.s.session_rules_apply(sym) and not kill_zone(now, parse_zones(self.s.kill_zones)):
            headlines = fetch_news(NEWS_MARKET_FOR_SYMBOL[sym])
            self._signal(setup, sym, "skipped_session", "outside kill zone",
                         ctx=build_context(setup, df1, btc_df, now, headlines))
            return

        # Daily cap: still a valid setup, so log it as a missed trade (hypothetical follow-up) without an LLM call.
        if self.risk.traded_today(sym):
            headlines = fetch_news(NEWS_MARKET_FOR_SYMBOL[sym])
            self._signal(setup, sym, "skipped_cap", "already traded this symbol today",
                         ctx=build_context(setup, df1, btc_df, now, headlines))
            return

        headlines = fetch_news(NEWS_MARKET_FOR_SYMBOL[sym])
        try:
            verdict, model = self.llm.ask("setup_filter", SYSTEM_FILTER, filter_prompt(setup, headlines), SetupVerdict)
        except LLMError as exc:
            # Retry on the next scans (the setup stays visible for a few candles); log it after 3 failed attempts.
            fails = int(self.store.get_kv(f"llm_fail:{key}", "0") or 0) + 1
            self.store.set_kv(f"llm_fail:{key}", str(fails))
            if fails == 1:
                self.d.alert(f"{sym} setup waiting, LLM unavailable: {str(exc)[:150]}")
            if fails >= 3:
                self._signal(setup, sym, "skipped_llm", f"llm unavailable x{fails}: {exc}",
                             ctx=build_context(setup, df1, btc_df, now, headlines))
            return
        ctx = build_context(setup, df1, btc_df, now, headlines, verdict)
        if verdict.decision != "take" or verdict.confidence < MIN_CONFIDENCE:
            self._signal(setup, sym, "skipped_llm", verdict.reason, verdict, model, ctx)
            return
        equity = self.equity()
        dec = self.risk.check(setup, equity)
        if not dec.allowed:
            self._signal(setup, sym, "skipped_risk", dec.reason, verdict, model, ctx)
            return
        self._open_trade(setup, dec.size, dec.risk_amount, equity, verdict, model, digest_hash(headlines), ctx)

    def _open_trade(self, setup: Setup, size: float, risk_amount: float, equity: float,
                    verdict: SetupVerdict, model: str, news_hash: str, ctx: dict | None = None) -> None:
        ts = now_utc()
        trade_id = f"{setup.symbol}-{ts.strftime('%Y%m%d%H%M%S')}"
        spread_bps = None
        if hasattr(self.broker, "book"):  # spread at the moment of execution
            try:
                bid, ask = self.broker.book(setup.symbol)
                spread_bps = (ask - bid) / ((ask + bid) / 2) * 10_000
            except Exception as exc:
                log.warning("spread unavailable for %s: %s", setup.symbol, type(exc).__name__)
        pos = self.broker.open(setup.symbol, setup.side, size, setup.entry, setup.sl, setup.tp, trade_id)
        # slippage in bps, positive = worse for us (paid more on a long, received less on a short)
        slip = bps(pos.entry, setup.entry) * (1 if setup.side == "long" else -1)
        ctx = ctx or {}
        self.store.insert("trades", {
            **{k: v for k, v in ctx.items() if k in TRADE_COLS},
            "intended_entry": setup.entry, "slippage_bps": slip, "spread_bps_entry": spread_bps,
            "trade_id": trade_id, "opened_at": pos.opened_at.isoformat(), "day": self.day(pos.opened_at),
            "market": SYMBOL_MARKET[setup.symbol], "symbol": setup.symbol, "broker": self.broker.name,
            "mode": self.s.mode, "side": setup.side, "strategy_tag": setup.tag, "setup_detail": setup.detail,
            "timeframe_entry": setup.tf_entry, "timeframe_htf": setup.tf_htf, "entry_price": pos.entry,
            "sl_price": setup.sl, "tp_price": setup.tp, "size": pos.size, "risk_pct": self.s.risk_pct,
            "risk_amount": risk_amount, "rr_planned": setup.rr, "news_bias": verdict.news_bias,
            "news_headlines_hash": news_hash, "llm_model": model, "llm_confidence": verdict.confidence,
            "llm_reason": verdict.reason, "equity_before": equity, "status": "open",
        })
        self._signal(setup, setup.symbol, "taken", verdict.reason, verdict, model, ctx)
        self.d.publish("trade_open", f"open:{trade_id}", formatter.trade_open_post(
            setup.symbol, setup.side, pos.entry, setup.sl, setup.tp, setup.rr, setup.detail, verdict.news_bias))

    def monitor_job(self) -> None:
        rows = self.store.query("SELECT * FROM trades WHERE status='open'")
        if not rows:
            return
        positions = {r["trade_id"]: OpenPosition(
            r["trade_id"], r["symbol"], r["side"], r["size"], r["entry_price"], r["sl_price"], r["tp_price"],
            datetime.fromisoformat(r["opened_at"])) for r in rows}
        fills: list[ClosedFill] = []
        try:
            if isinstance(self.broker, SimBroker):
                for p in positions.values():
                    c = fetch_klines(p.symbol, "5m", 500)
                    f = self.broker.check_candles(p, c)
                    if f:
                        fills.append(f)
            else:
                fills = self.broker.poll_closed(list(positions.values()))
        except Exception as exc:
            eid = log_error(log, "monitor", exc)
            self.d.alert(f"trade monitor failed [{eid}]")
            return
        for f in fills:
            try:
                self.close_trade(positions[f.trade_id], f)
            except Exception as exc:
                eid = log_error(log, f"close {f.trade_id}", exc)
                self.d.alert(f"closing {f.trade_id} failed [{eid}]")

    def flatten_job(self) -> None:
        """Time-based exit: close every open trade at market (scheduled at FLATTEN_TIMES, NY time)."""
        rows = self.store.query("SELECT * FROM trades WHERE status='open' AND mode!='backtest'")
        rows = [r for r in rows if self.s.session_rules_apply(r["symbol"])]   # crypto is not time-stopped
        for r in rows:
            pos = OpenPosition(r["trade_id"], r["symbol"], r["side"], r["size"], r["entry_price"], r["sl_price"],
                               r["tp_price"], datetime.fromisoformat(r["opened_at"]))
            try:
                self.store.set_kv(f"time_exit:{pos.trade_id}", "1")
                if hasattr(self.broker, "flatten"):
                    self.broker.flatten(pos.symbol)   # the next monitor pass books it (reason manual -> time)
                else:
                    px = float(fetch_klines(pos.symbol, "5m", 5)["close"].iloc[-1])
                    self.close_trade(pos, ClosedFill(pos.trade_id, px, "manual", now_utc(), 0.0))
            except Exception as exc:
                eid = log_error(log, f"flatten {pos.trade_id}", exc)
                self.d.alert(f"time exit {pos.trade_id} failed [{eid}]")
        if rows and hasattr(self.broker, "flatten"):
            self.monitor_job()

    def close_trade(self, pos: OpenPosition, fill: ClosedFill) -> None:
        if fill.exit_reason == "manual" and self.store.get_kv(f"time_exit:{pos.trade_id}"):
            fill.exit_reason = "time"   # closed by the session time-stop, not by hand
        row = self.store.query("SELECT * FROM trades WHERE trade_id=?", (pos.trade_id,))[0]
        sign = 1 if pos.side == "long" else -1
        gross = (fill.exit_price - pos.entry) * pos.size * sign
        pnl = gross - fill.fees
        risk_amount = row["risk_amount"] or 0.0
        r = pnl / risk_amount if risk_amount else 0.0
        mae = mfe = None
        try:
            c = fetch_klines(pos.symbol, "5m", 1000)
            c = c[(c["time"] >= pos.opened_at.replace(microsecond=0)) & (c["time"] <= fill.closed_at)]
            dist = abs(pos.entry - pos.sl)
            if len(c) and dist > 0:
                adverse = (pos.entry - c["low"].min()) if sign == 1 else (c["high"].max() - pos.entry)
                favour = (c["high"].max() - pos.entry) if sign == 1 else (pos.entry - c["low"].min())
                mae, mfe = round(max(adverse, 0) / dist, 3), round(max(favour, 0) / dist, 3)
        except Exception as exc:
            log.warning("mae/mfe unavailable for %s: %s", pos.trade_id, type(exc).__name__)
        planned = {"tp": pos.tp, "sl": pos.sl}.get(fill.exit_reason)  # manual closes have no planned level
        # positive = worse than planned (e.g. a long stopped out below its stop level)
        exit_slip = (planned - fill.exit_price) * sign / planned * 10_000 if planned else None
        upd = {
            "exit_slippage_bps": exit_slip,
            "closed_at": fill.closed_at.isoformat(), "closed_day": self.day(fill.closed_at),
            "duration_min": (fill.closed_at - pos.opened_at).total_seconds() / 60, "exit_price": fill.exit_price,
            "exit_reason": fill.exit_reason, "fees": fill.fees, "pnl_abs": pnl,
            "pnl_pct": pnl / row["equity_before"] * 100 if row["equity_before"] else None, "r_multiple": r,
            "mae": mae, "mfe": mfe, "equity_after": (row["equity_before"] or 0) + pnl, "status": "closed",
        }
        self.store.update("trades", "trade_id", pos.trade_id, upd)
        closed = self.store.query("SELECT * FROM trades WHERE trade_id=?", (pos.trade_id,))[0]
        self.d.publish("trade_closed", f"close:{pos.trade_id}", formatter.trade_closed_post(closed))

    # ---------- missed-trade follow-ups ----------
    def followup_job(self) -> None:
        """Fill what skipped setups would have done 1h / 4h / 24h later (the Q2-audit evidence)."""
        horizon = (now_utc() - timedelta(hours=72)).isoformat()   # 5m klines (limit 1500) cover ~5 days
        rows = self.store.query(
            "SELECT * FROM signals WHERE decision!='taken' AND entry IS NOT NULL AND side IS NOT NULL AND ts>=? "
            "AND (followup_1h_done=0 OR followup_4h_done=0 OR hyp_result IS NULL)", (horizon,))
        candles: dict[str, pd.DataFrame] = {}
        for r in rows:
            row = dict(r)
            try:
                if row["symbol"] not in candles:
                    candles[row["symbol"]] = fetch_klines(row["symbol"], "5m", 1500)
                upd = compute_followups(row, candles[row["symbol"]], now_utc())
            except Exception as exc:
                eid = log_error(log, f"followup {row['id']}", exc)
                log.warning("followup skipped for signal %s [%s]", row["id"], eid)
                continue
            if upd:
                self.store.update("signals", "id", row["id"], upd)

    # ---------- recap / heartbeat ----------
    def recap_job(self) -> None:
        day = self.day()
        closed = self.store.query("SELECT * FROM trades WHERE status='closed' AND closed_day=?", (day,))
        open_n = self.store.query("SELECT COUNT(*) AS n FROM trades WHERE status='open'")[0]["n"]
        start = datetime.now(ZoneInfo(self.s.timezone)).replace(hour=0, minute=0, second=0, microsecond=0)
        skipped = [f"{r['symbol']} ({r['reason'][:60]})" for r in self.store.query(
            "SELECT symbol, reason FROM signals WHERE decision LIKE 'skipped%' AND ts>=?",
            (start.astimezone(timezone.utc).isoformat(),))]
        agg = self.store.query(
            "SELECT COUNT(*) AS n, COALESCE(SUM(pnl_abs>0),0) AS w, COALESCE(SUM(pnl_abs),0) AS p "
            "FROM trades WHERE status='closed'")[0]
        label = datetime.now(ZoneInfo(self.s.timezone)).strftime("%a %b %d, %Y")
        self.d.publish("recap", f"recap:{day}", formatter.recap_post(
            label, closed, open_n, skipped, agg["n"], agg["w"], agg["p"]))

    def report_job(self, period: str = "week", notify: bool = True) -> str:
        """Write the markdown report (private) and send a short headline to Telegram. Returns the headline HTML."""
        path, head = write_report(self.store, self.s.timezone, now_utc(), self.s.report_dir, period)
        wr = f"{head['win_rate']:.0f}%" if head["win_rate"] is not None else "n/a"
        avg_r = f"{head['avg_r']:+.2f}R" if head["avg_r"] is not None else "n/a"
        text = (f"📝 <b>{period.capitalize()} report ready</b> · <code>{formatter.esc(path.name)}</code>\n"
                f"Trades <b>{head['trades']}</b> · Win rate <b>{wr}</b> · P&amp;L "
                f"<code>{formatter._money(head['pnl'])}</code> · Avg <code>{avg_r}</code>\n"
                f"Skipped setups tracked: <b>{head['missed']}</b>")
        if notify:
            self.d.publish("report", f"report:{path.stem}:{now_utc().strftime('%Y%m%d')}", text, facebook=False)
        return text

    def handle_command(self, cmd: str) -> str | None:
        """Telegram commands -> HTML reply (owner chat only; filtering happens in the listener)."""
        periods = {"/today": ("today",), "/week": ("week",), "/month": ("month",),
                   "/stats": ("today", "week", "month", "all"), "/dashboard": ("today", "week", "month", "all")}
        if cmd in periods:
            return dashboard_html(self.store, self.s.timezone, now_utc(), self.equity(), periods[cmd])
        if cmd == "/report":
            return self.report_job("week", notify=False)
        if cmd in ("/help", "/start"):
            return "<b>Commands</b>\n" + "\n".join(f"/{c} — {d}" for c, d in COMMANDS)
        return None

    def heartbeat_job(self) -> None:
        self.d.publish("heartbeat", f"hb:{self.day()}", (
            f"💓 finagent alive | mode={self.s.mode} broker={self.broker.name} equity={self.equity():,.2f} "
            f"auto_publish={self.s.auto_publish} llm={'on' if self.llm.enabled else 'OFF'}"), facebook=False)


# ---------- replay (backtest) ----------
def replay(symbol: str, s: Settings, store: Store, days: int = 40, sessions: bool | None = None) -> dict:
    """Walk historical candles with the rule-based strategy only (no LLM, no posts). Fills a dataset.

    `sessions` (default: session rules per SESSION_SYMBOLS) applies the kill-zone entry gate and the FLATTEN_TIMES time-stop,
    so you can compare with `sessions=False`. Time-stop approximation: exits at the close of the 1h candle
    that contains the flatten time."""
    use_sessions = s.session_rules_apply(symbol) if sessions is None else sessions
    zones = parse_zones(s.kill_zones) if use_sessions else []
    flat_times = parse_times(s.flatten_times) if use_sessions else []
    df1 = fetch_klines(symbol, "1h", 1500)
    df4 = fetch_klines(symbol, "4h", 1500)
    btc1 = df1 if symbol == "BTCUSDT" else fetch_klines("BTCUSDT", "1h", 1500)
    risk = RiskManager(s, store)
    equity = s.start_equity
    open_pos: tuple[OpenPosition, dict] | None = None
    sim = SimBroker(equity)
    start = max(120, len(df1) - days * 24)
    for i in range(start, len(df1)):
        t = df1["time"].iloc[i].to_pydatetime()
        window = df1.iloc[: i + 1]
        if open_pos:
            pos, meta = open_pos
            c = df1.iloc[i : i + 1]
            meta["hi"], meta["lo"] = max(meta["hi"], float(c["high"].iloc[0])), min(meta["lo"], float(c["low"].iloc[0]))
            f = sim.check_candles(pos, c.assign(time=c["time"]))
            if not f and flat_times:   # time-stop: exit at the close of the candle containing a flatten time
                if flatten_in_window(t, t + timedelta(hours=1), flat_times):
                    f = ClosedFill(pos.trade_id, float(c["close"].iloc[0]), "time", t + timedelta(hours=1), 0.0)
            if f:
                sign = 1 if pos.side == "long" else -1
                dist = abs(pos.entry - pos.sl)
                adverse = (pos.entry - meta["lo"]) if sign == 1 else (meta["hi"] - pos.entry)
                favour = (meta["hi"] - pos.entry) if sign == 1 else (pos.entry - meta["lo"])
                pnl = (f.exit_price - pos.entry) * pos.size * sign - f.fees
                equity += pnl
                store.update("trades", "trade_id", pos.trade_id, {
                    "closed_at": f.closed_at.isoformat(), "closed_day": local_day(f.closed_at, s.timezone),
                    "duration_min": (f.closed_at - pos.opened_at).total_seconds() / 60, "exit_price": f.exit_price,
                    "exit_reason": f.exit_reason, "fees": f.fees, "pnl_abs": pnl,
                    "pnl_pct": pnl / meta["eq"] * 100, "r_multiple": pnl / meta["risk"],
                    "mae": round(max(adverse, 0) / dist, 3), "mfe": round(max(favour, 0) / dist, 3),
                    "equity_after": equity, "status": "closed"})
                open_pos = None
            continue
        if risk.traded_today(symbol, t):
            continue
        if zones and not kill_zone(t + timedelta(hours=1), zones):   # the order would go in at the next candle open
            continue
        htf = df4[df4["time"] + pd.Timedelta(hours=4) <= t + pd.Timedelta(hours=1)]
        setup = find_setup(symbol, window, htf, s.min_rr)
        if not setup:
            continue
        dec = risk.check(setup, equity, t)
        if not dec.allowed:
            continue
        tid = f"{symbol}-{t.strftime('%Y%m%d%H%M')}"
        pos = OpenPosition(tid, symbol, setup.side, dec.size, setup.entry, setup.sl, setup.tp,
                           t + pd.Timedelta(hours=1))
        ctx = build_context(setup, window, btc1[btc1["time"] <= t], t)  # candle-derivable context only
        store.insert("trades", {
            **{k: v for k, v in ctx.items() if k in TRADE_COLS},
            "trade_id": tid, "opened_at": pos.opened_at.isoformat(), "day": local_day(t, s.timezone),
            "market": SYMBOL_MARKET[symbol], "symbol": symbol, "broker": "replay", "mode": "backtest",
            "side": setup.side, "strategy_tag": setup.tag, "setup_detail": setup.detail,
            "timeframe_entry": setup.tf_entry, "timeframe_htf": setup.tf_htf, "entry_price": setup.entry,
            "sl_price": setup.sl, "tp_price": setup.tp, "size": dec.size, "risk_pct": s.risk_pct,
            "risk_amount": dec.risk_amount, "rr_planned": setup.rr, "equity_before": equity, "status": "open"})
        open_pos = (pos, {"eq": equity, "risk": dec.risk_amount, "hi": setup.entry, "lo": setup.entry})
    rows = store.query("SELECT pnl_abs FROM trades WHERE status='closed' AND symbol=?", (symbol,))
    wins = sum(1 for r in rows if r["pnl_abs"] > 0)
    return {"symbol": symbol, "trades": len(rows), "wins": wins, "pnl": sum(r["pnl_abs"] for r in rows),
            "end_equity": equity}


def build_broker(s: Settings) -> Broker:
    if s.binance_key and s.binance_secret and s.mode in ("paper",):
        return BinanceTestnet(s)
    log.warning("Binance testnet keys missing or mode!=paper: using local SimBroker")
    return SimBroker(s.start_equity)
