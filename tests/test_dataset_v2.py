import sqlite3
from datetime import datetime, timedelta, timezone

import numpy as np
import pandas as pd
import pytest

from finagent.broker.base import ClosedFill
from finagent.broker.sim import SimBroker
from finagent.context import btc_context, build_context, compute_followups, level_context, regime_tag, session_tag
from finagent.engine import Engine
from finagent.ingest.news import NewsItem
from finagent.llm.client import LLMError
from finagent.llm.schemas import SetupVerdict
from finagent.report import build_report, write_report
from finagent.store.db import SCHEMA, Store
from finagent.strategy.indicators import Setup

from .conftest import make_df

NOW = datetime(2026, 12, 8, 4, 0, tzinfo=timezone.utc)  # Tue 12:00 in Manila


# ---------- migration ----------
def test_migration_adds_columns_keeps_data_and_is_idempotent(tmp_path):
    path = str(tmp_path / "old.db")
    old = sqlite3.connect(path)
    old.executescript(SCHEMA)   # the v1 schema: no context columns
    old.execute("INSERT INTO trades (trade_id, symbol, status, pnl_abs) VALUES ('old1','BTCUSDT','closed',12.5)")
    old.commit()
    old.close()
    for _ in range(2):          # second open must be a no-op
        s = Store(path)
        cols = {r[1] for r in s.query("PRAGMA table_info(trades)")}
        assert {"session", "regime", "catalyst_headline", "slippage_bps", "rules_version"} <= cols
        sig = {r[1] for r in s.query("PRAGMA table_info(signals)")}
        assert {"setup_key", "px_1h", "px_4h", "hyp_result", "followup_4h_done"} <= sig
        assert s.query("SELECT pnl_abs FROM trades WHERE trade_id='old1'")[0]["pnl_abs"] == 12.5
        assert s.get_kv("schema_version") == "2"
        s.close()


# ---------- context tags ----------
@pytest.mark.parametrize("hour,expected", [(0, "asia"), (6, "asia"), (7, "london"), (12, "london"),
                                           (13, "london_ny_overlap"), (15, "london_ny_overlap"), (16, "ny"),
                                           (20, "ny"), (21, "off_hours"), (23, "off_hours")])
def test_session_tag_boundaries(hour, expected):
    assert session_tag(datetime(2026, 12, 8, hour, 30, tzinfo=timezone.utc)) == expected   # a Tuesday


def test_session_weekend():
    assert session_tag(datetime(2026, 12, 5, 10, 0, tzinfo=timezone.utc)) == "weekend"      # Saturday


def test_regime_tags():
    rng = np.random.default_rng(1)
    trending = make_df(np.linspace(100, 200, 260) + rng.normal(0, 0.3, 260))
    assert regime_tag(trending) == "trending"
    x = np.arange(260)
    ranging = make_df(100 + 2 * np.sin(2 * np.pi * x / 8) + rng.normal(0, 0.2, 260))
    assert regime_tag(ranging) == "ranging"
    calm = list(100 + 0.5 * np.sin(np.arange(250) / 3.0))
    spike = calm + [calm[-1] + d for d in (8, -9, 10, -11, 12)]
    assert regime_tag(make_df(spike, spread=0.3)) == "high_vol"
    assert regime_tag(make_df([100.0] * 50)) == "unknown"


def zigzag_df(extra):
    x = np.arange(120)
    return make_df(list(100 + 3 * np.sin(2 * np.pi * x / 12)) + extra, spread=0.3)


def test_btc_structure_break_is_side_aware():
    broke = zigzag_df([99, 98, 96, 95.5, 95])            # closes below the last confirmed swing low (~97)
    assert btc_context(broke, "long")["btc_structure_break"] == 1
    assert btc_context(broke, "short")["btc_structure_break"] == 0
    assert btc_context(None, "long")["btc_structure_break"] is None
    assert btc_context(make_df([100.0] * 20), "long")["btc_trend"] is None


def make_setup(**kw):
    base = dict(symbol="BTCUSDT", side="long", entry=100.0, sl=98.0, tp=106.0, tag="smc", detail="sweep",
                tf_entry="1h", tf_htf="4h", htf_bias="bull", level=97.5, level_kind="swept_low", atr=1.5,
                setup_time=pd.Timestamp("2026-12-08T03:00:00Z"))
    base.update(kw)
    return Setup(**base)


def test_setup_key_is_stable_per_sweep_candle():
    a, b = make_setup(), make_setup(entry=101.0)          # same sweep candle, different current price
    assert a.setup_key == b.setup_key
    assert a.setup_key != make_setup(setup_time=pd.Timestamp("2026-12-08T04:00:00Z")).setup_key
    assert a.setup_key != make_setup(side="short").setup_key


def test_level_context_distance_now_and_at_news():
    df = make_df([100, 100, 100.5, 101], spread=0.1)      # hourly candles from 2025-01-01 00:00
    news_ts = df["time"].iloc[2].to_pydatetime() + timedelta(minutes=20)
    out = level_context(98.0, 101.0, 1.5, df, news_ts)
    assert out["level_dist_atr"] == pytest.approx(2.0)
    assert out["px_at_news"] == pytest.approx(100.5) and out["level_dist_at_news_atr"] == pytest.approx(1.6667, abs=1e-3)
    assert level_context(98.0, 101.0, 1.5, df, datetime(2020, 1, 1, tzinfo=timezone.utc))["px_at_news"] is None
    assert level_context(None, 101.0, 1.5, df, None)["level_dist_atr"] is None


def test_build_context_with_and_without_llm():
    df = make_df(100 + np.sin(np.arange(260) / 5.0))
    heads = [NewsItem("crypto", f"Headline {i}", f"http://x/{i}", "Src", "s", NOW - timedelta(minutes=30 * (i + 1)))
             for i in range(4)]
    v = SetupVerdict(decision="take", news_bias="bullish", confidence=0.8, sentiment=0.6, catalyst_index=1)
    ctx = build_context(make_setup(), df, df, NOW, heads, v)
    assert ctx["rules_version"] == "2027Q1-v2" and ctx["session"] == "asia"      # NOW is 04:00 UTC
    assert ctx["catalyst_headline"] == "Headline 1" and ctx["catalyst_source"] == "Src"
    assert ctx["news_age_min"] == pytest.approx(60.0) and ctx["llm_sentiment"] == 0.6
    assert ctx["sl_dist_pct"] == pytest.approx(2.0) and ctx["tp_dist_pct"] == pytest.approx(6.0)
    assert len(__import__("json").loads(ctx["headlines_json"])) == 3
    bare = build_context(make_setup(), df, None, NOW, heads, None)   # LLM not consulted (e.g. daily cap)
    assert bare["catalyst_headline"] is None and bare["llm_sentiment"] is None and bare["btc_trend"] is None


def test_verdict_tolerates_missing_or_garbled_new_fields():
    assert SetupVerdict.model_validate({"decision": "skip"}).sentiment == 0.0
    v = SetupVerdict.model_validate({"decision": "take", "sentiment": "1.7", "catalyst_index": "x"})
    assert v.sentiment == 1.0 and v.catalyst_index is None
    assert SetupVerdict.model_validate({"decision": "take", "sentiment": -5, "catalyst_index": "2"}).catalyst_index == 2


# ---------- missed-trade follow-ups ----------
def candles_5m(start, closes, spread=0.05):
    closes = np.asarray(closes, dtype=float)
    opens = np.concatenate([[closes[0]], closes[:-1]])
    t = pd.date_range(start, periods=len(closes), freq="5min", tz="UTC")
    return pd.DataFrame({"time": t, "open": opens, "high": np.maximum(opens, closes) + spread,
                         "low": np.minimum(opens, closes) - spread, "close": closes, "volume": 1.0})


def sig_row(**kw):
    row = {"ts": "2026-12-08T00:00:00+00:00", "entry": 100.0, "sl": 98.0, "tp": 104.0, "side": "long",
           "followup_1h_done": 0, "followup_4h_done": 0, "hyp_result": None}
    row.update(kw)
    return row


def test_followup_stages_fill_in_order():
    t0 = pd.Timestamp("2026-12-08T00:00:00Z")
    c = candles_5m(t0, np.linspace(100, 103, 400))        # drifts up ~ +3 over ~33h, never reaches tp 104
    row = sig_row()
    assert compute_followups(row, c, t0.to_pydatetime() + timedelta(minutes=30)) == {}   # too early
    u1 = compute_followups(row, c, t0.to_pydatetime() + timedelta(hours=1, minutes=1))
    assert set(u1) == {"px_1h", "hyp_r_1h", "followup_1h_done"} and u1["hyp_r_1h"] > 0
    row.update(u1)
    u4 = compute_followups(row, c, t0.to_pydatetime() + timedelta(hours=4, minutes=1))
    assert {"px_4h", "hyp_r_4h", "hyp_mfe_r", "hyp_mae_r", "followup_4h_done"} <= set(u4) and "px_1h" not in u4
    assert u4["hyp_mfe_r"] >= u4["hyp_r_4h"] >= 0
    row.update(u4)
    assert compute_followups(row, c, t0.to_pydatetime() + timedelta(hours=5)) == {}      # nothing left to fill
    u24 = compute_followups(row, c, t0.to_pydatetime() + timedelta(hours=25))
    assert u24 == {"hyp_result": "neither"}


@pytest.mark.parametrize("closes,expected", [
    (list(np.linspace(100, 105, 60)) + [105] * 260, "tp_first"),
    (list(np.linspace(100, 96, 60)) + [96] * 260, "sl_first"),
])
def test_followup_first_touch(closes, expected):
    t0 = pd.Timestamp("2026-12-08T00:00:00Z")
    u = compute_followups(sig_row(followup_1h_done=1, followup_4h_done=1), candles_5m(t0, closes),
                          t0.to_pydatetime() + timedelta(hours=25))
    assert u["hyp_result"] == expected


def test_followup_short_side_signs():
    t0 = pd.Timestamp("2026-12-08T00:00:00Z")
    c = candles_5m(t0, np.linspace(100, 97, 100))         # falling price
    u = compute_followups(sig_row(side="short", sl=102.0, tp=96.0), c, t0.to_pydatetime() + timedelta(hours=2))
    assert u["hyp_r_1h"] > 0                              # a short profits when price falls


# ---------- engine: dedupe, skipped_cap, LLM retry, execution fields ----------
class FakeDispatcher:
    def __init__(self): self.posts, self.alerts = [], []
    def publish(self, kind, key, text, facebook=True): self.posts.append((kind, key, text, facebook))
    def alert(self, text): self.alerts.append(text)


class FakeLLM:
    enabled = True
    def __init__(self, verdict=None, fail=False): self.verdict, self.fail, self.calls = verdict, fail, 0
    def ask(self, purpose, system, user, schema):
        self.calls += 1
        if self.fail:
            raise LLMError("all models failed")
        return self.verdict, "test-model"


@pytest.fixture
def scan_env(monkeypatch, settings, store):
    df = make_df(100 + np.sin(np.arange(300) / 5.0))
    heads = [NewsItem("crypto", "Big ETF inflow", "http://x/1", "CoinDesk", "s", datetime.now(timezone.utc))]
    state = {"setup": make_setup()}
    monkeypatch.setattr("finagent.engine.fetch_klines", lambda *a, **k: df)
    monkeypatch.setattr("finagent.engine.drop_unclosed", lambda d, m: d)
    monkeypatch.setattr("finagent.engine.fetch_news", lambda m: heads)
    monkeypatch.setattr("finagent.engine.find_setup", lambda *a, **k: state["setup"])
    d = FakeDispatcher()
    eng = Engine(settings, store, SimBroker(), FakeLLM(SetupVerdict(
        decision="take", news_bias="bullish", confidence=0.8, sentiment=0.5, catalyst_index=0)), d)
    return eng, state, d, store


def test_scan_takes_trade_logs_context_and_dedupes(scan_env):
    eng, state, d, store = scan_env
    eng._scan_symbol("BTCUSDT", None)
    t = dict(store.query("SELECT * FROM trades")[0])
    assert t["rules_version"] == "2027Q1-v2" and t["session"]
    assert t["regime"] in ("trending", "ranging", "high_vol")
    assert t["catalyst_headline"] == "Big ETF inflow" and t["catalyst_source"] == "CoinDesk"
    assert t["llm_sentiment"] == 0.5 and t["level_price"] == 97.5 and t["level_kind"] == "swept_low"
    assert t["intended_entry"] == 100.0 and t["slippage_bps"] == pytest.approx(0.0)
    assert t["sl_dist_pct"] == pytest.approx(2.0) and t["atr_at_entry"] == 1.5
    sig = store.query("SELECT * FROM signals")
    assert len(sig) == 1 and sig[0]["decision"] == "taken" and sig[0]["setup_key"] == state["setup"].setup_key
    eng._scan_symbol("BTCUSDT", None)                     # same setup again an hour later
    assert len(store.query("SELECT * FROM signals")) == 1 and eng.llm.calls == 1


def test_scan_logs_skipped_cap_without_llm_call(scan_env):
    eng, state, d, store = scan_env
    eng._scan_symbol("BTCUSDT", None)                     # takes the day's trade
    state["setup"] = make_setup(setup_time=pd.Timestamp("2026-12-08T06:00:00Z"))   # a new, later setup
    eng._scan_symbol("BTCUSDT", None)
    rows = store.query("SELECT decision, rules_version, headlines_json FROM signals ORDER BY id")
    assert [r["decision"] for r in rows] == ["taken", "skipped_cap"]
    assert rows[1]["rules_version"] == "2027Q1-v2" and rows[1]["headlines_json"]
    assert eng.llm.calls == 1                             # no LLM spend on a setup we cannot trade


def test_scan_llm_skip_and_risk_skip_are_logged_with_context(scan_env):
    eng, state, d, store = scan_env
    eng.llm.verdict = SetupVerdict(decision="skip", news_bias="bearish", confidence=0.9, sentiment=-0.7,
                                   catalyst_index=0, reason="CPI risk")
    eng._scan_symbol("BTCUSDT", None)
    r = dict(store.query("SELECT * FROM signals")[0])
    assert r["decision"] == "skipped_llm" and r["reason"] == "CPI risk" and r["llm_sentiment"] == -0.7
    assert r["catalyst_headline"] == "Big ETF inflow" and r["entry"] == 100.0 and r["followup_4h_done"] == 0
    assert store.query("SELECT COUNT(*) AS n FROM trades")[0]["n"] == 0


def test_llm_outage_retries_then_logs_after_three_attempts(scan_env):
    eng, state, d, store = scan_env
    eng.llm = FakeLLM(fail=True)
    eng._scan_symbol("BTCUSDT", None)
    eng._scan_symbol("BTCUSDT", None)
    assert store.query("SELECT COUNT(*) AS n FROM signals")[0]["n"] == 0      # still retrying, not lost
    assert len(d.alerts) == 1                                                  # alerted once, not every hour
    eng._scan_symbol("BTCUSDT", None)
    row = store.query("SELECT decision, reason FROM signals")[0]
    assert row["decision"] == "skipped_llm" and "llm unavailable x3" in row["reason"]


class SlippyBroker(SimBroker):
    def __init__(self, fill): super().__init__(); self.fill = fill
    def open(self, symbol, side, size, entry, sl, tp, trade_id):
        pos = super().open(symbol, side, size, entry, sl, tp, trade_id)
        pos.entry = self.fill
        return pos
    def book(self, symbol): return 99.9, 100.1


@pytest.mark.parametrize("side,fill,expected", [("long", 100.2, 20.0), ("long", 99.8, -20.0),
                                                ("short", 99.8, 20.0), ("short", 100.2, -20.0)])
def test_entry_slippage_sign_is_positive_when_worse(settings, store, side, fill, expected):
    sl, tp = (98.0, 106.0) if side == "long" else (102.0, 94.0)
    eng = Engine(settings, store, SlippyBroker(fill), None, FakeDispatcher())
    v = SetupVerdict(decision="take", confidence=0.9)
    eng._open_trade(make_setup(side=side, sl=sl, tp=tp), 10.0, 100.0, 10000.0, v, "m", "h", {})
    t = dict(store.query("SELECT * FROM trades")[0])
    assert t["slippage_bps"] == pytest.approx(expected) and t["intended_entry"] == 100.0
    assert t["spread_bps_entry"] == pytest.approx(20.0, abs=0.1)      # (100.1-99.9)/100 = 20 bps


def test_exit_slippage_vs_planned_level(monkeypatch, settings, store):
    monkeypatch.setattr("finagent.engine.fetch_klines", lambda *a, **k: make_df([100.0] * 10))
    eng = Engine(settings, store, SimBroker(), None, FakeDispatcher())
    eng._open_trade(make_setup(), 10.0, 100.0, 10000.0, SetupVerdict(decision="take", confidence=0.9), "m", "h", {})
    row = store.query("SELECT * FROM trades")[0]
    from finagent.broker.base import OpenPosition
    pos = OpenPosition(row["trade_id"], "BTCUSDT", "long", 10.0, 100.0, 98.0, 106.0,
                       datetime.fromisoformat(row["opened_at"]))
    eng.close_trade(pos, ClosedFill(row["trade_id"], 97.9, "sl", datetime.now(timezone.utc), 1.0))   # stopped 0.1 below
    t = dict(store.query("SELECT * FROM trades")[0])
    assert t["exit_slippage_bps"] == pytest.approx(10.2, abs=0.1) and t["status"] == "closed"
    eng.close_trade(pos, ClosedFill(row["trade_id"], 100.5, "manual", datetime.now(timezone.utc), 1.0))
    assert store.query("SELECT exit_slippage_bps FROM trades")[0]["exit_slippage_bps"] is None   # no planned level


def test_followup_job_fills_once_and_not_again(monkeypatch, settings, store):
    t0 = datetime.now(timezone.utc) - timedelta(hours=5)
    store.insert("signals", {"ts": t0.isoformat(), "symbol": "BTCUSDT", "decision": "skipped_llm", "side": "long",
                             "entry": 100.0, "sl": 98.0, "tp": 104.0, "setup_key": "k1"})
    calls = []
    start = pd.Timestamp(t0).floor("5min")

    def fake_klines(sym, tf, n=500):
        calls.append(tf)
        return candles_5m(start - pd.Timedelta(minutes=5), np.linspace(100, 102, 80))

    monkeypatch.setattr("finagent.engine.fetch_klines", fake_klines)
    eng = Engine(settings, store, SimBroker(), None, FakeDispatcher())
    eng.followup_job()
    r = dict(store.query("SELECT * FROM signals")[0])
    assert r["followup_1h_done"] == 1 and r["followup_4h_done"] == 1 and r["px_1h"] and r["px_4h"]
    assert r["hyp_r_4h"] is not None and r["hyp_result"] is None        # 24h mark not reached yet
    before = dict(r)
    eng.followup_job()
    assert dict(store.query("SELECT * FROM signals")[0]) == before       # idempotent


# ---------- report ----------
def add_trade(store, tid, pnl, r, version="2027Q1-v2", mode="paper", **kw):
    row = {"trade_id": tid, "symbol": "BTCUSDT", "side": "long", "status": "closed", "mode": mode,
           "closed_day": "2026-12-07", "closed_at": f"2026-12-07T0{len(tid) % 9}:00:00+00:00", "pnl_abs": pnl,
           "r_multiple": r, "risk_amount": 100.0, "fees": 4.0, "strategy_tag": "smc", "session": "asia",
           "regime": "trending", "news_bias": "bullish", "llm_sentiment": 0.6, "exit_reason": "tp",
           "setup_detail": "sweep", "rules_version": version, "slippage_bps": 2.0, "spread_bps_entry": 1.0}
    row.update(kw)
    store.insert("trades", row)


def test_report_contents_and_exclusions(store, tmp_path):
    add_trade(store, "a1", 200.0, 2.0)
    add_trade(store, "bb2", -100.0, -1.0, catalyst_headline="Fed hikes rates", session="ny")
    add_trade(store, "ccc3", 500.0, 5.0, mode="backtest")            # must be excluded from the live report
    add_trade(store, "dddd4", 50.0, 0.5, closed_day="2026-10-01")    # outside the window
    store.insert("signals", {"ts": "2026-12-06T10:00:00+00:00", "symbol": "ETHUSDT", "decision": "skipped_llm",
                             "side": "long", "entry": 100.0, "sl": 98.0, "tp": 104.0, "hyp_r_1h": 0.5,
                             "hyp_r_4h": 1.5, "hyp_result": "tp_first", "rules_version": "2027Q1-v2"})
    md, head, stem = build_report(store, "Asia/Manila", NOW, "week")
    assert head["trades"] == 2 and head["wins"] == 1 and head["pnl"] == 100.0 and head["missed"] == 1
    assert stem == "2026-W50"
    for needle in ("## Summary", "### By session", "### By regime", "## Execution quality", "## Missed trades",
                   "skipped_llm", "## Worst 3 trades", "Fed hikes rates", "## Data quality", "+$100.00",
                   "2027Q1-v2", "Only 2 closed trades"):
        assert needle in md, needle
    assert "More than one rules_version" not in md
    path, _ = write_report(store, "Asia/Manila", NOW, str(tmp_path), "week")
    assert path.name == "2026-W50.md" and path.read_text(encoding="utf-8") == md


def test_report_warns_on_mixed_rules_versions(store):
    add_trade(store, "a1", 10.0, 0.1)
    add_trade(store, "bb2", 10.0, 0.1, version="2027Q2-v1")
    md, _, _ = build_report(store, "Asia/Manila", NOW, "week")
    assert "More than one rules_version" in md


def test_report_empty_window_does_not_crash(store):
    md, head, _ = build_report(store, "Asia/Manila", NOW, "month")
    assert head["trades"] == 0 and "no closed trades" in md and "_no data_" in md


def test_engine_report_command_and_job(settings, store, tmp_path):
    from finagent.config import Settings
    s = Settings(_env_file=None, TIMEZONE="Asia/Manila", REPORT_DIR=str(tmp_path))
    d = FakeDispatcher()
    eng = Engine(s, store, SimBroker(), None, d)
    assert "report ready" in eng.handle_command("/report") and d.posts == []     # /report does not re-post
    eng.report_job("week")
    assert d.posts[0][0] == "report" and d.posts[0][3] is False                  # Telegram only, never Facebook
    assert any(p.suffix == ".md" for p in tmp_path.iterdir())


def test_feed_source_is_trimmed_to_publisher_name():
    import feedparser
    from finagent.ingest.news import parse_feed
    xml = ('<rss version="2.0"><channel><title>CoinDesk: Bitcoin, Ethereum, Crypto News and Price Data</title>'
           '<item><title>ETF inflows rise</title><link>http://x</link></item></channel></rss>')
    assert parse_feed("crypto", feedparser.parse(xml))[0].source == "CoinDesk"
