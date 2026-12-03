from datetime import datetime, timezone

import pytest

from finagent.broker.base import OpenPosition
from finagent.broker.sim import SimBroker
from finagent.sessions import flatten_in_window, kill_zone, parse_times, parse_zones

from .test_dataset_v2 import FakeDispatcher, scan_env  # noqa: F401  (fixture)

ZONES = parse_zones("london:02:00-05:00,ny:07:00-10:00")


def utc(y, mo, d, h, mi=0):
    return datetime(y, mo, d, h, mi, tzinfo=timezone.utc)


@pytest.mark.parametrize("ts,expected", [
    (utc(2026, 12, 8, 7, 0), "london"),      # winter: NY = UTC-5, so 07:00 UTC = 02:00 NY
    (utc(2026, 12, 8, 9, 59), "london"),
    (utc(2026, 12, 8, 10, 0), None),         # 05:00 NY, end is exclusive
    (utc(2026, 12, 8, 12, 0), "ny"),         # 07:00 NY
    (utc(2026, 12, 8, 14, 59), "ny"),
    (utc(2026, 12, 8, 15, 0), None),
    (utc(2026, 7, 7, 6, 0), "london"),       # summer: NY = UTC-4, so 06:00 UTC = 02:00 NY (DST handled)
    (utc(2026, 7, 7, 11, 0), "ny"),
    (utc(2026, 12, 12, 12, 0), None),        # Saturday
])
def test_kill_zone_is_ny_time_and_dst_aware(ts, expected):
    assert kill_zone(ts, ZONES) == expected


def test_flatten_window_weekday_only():
    times = parse_times("11:30")
    assert flatten_in_window(utc(2026, 12, 8, 16, 0), utc(2026, 12, 8, 17, 0), times)      # 11:00-12:00 NY Tue
    assert not flatten_in_window(utc(2026, 12, 8, 17, 0), utc(2026, 12, 8, 18, 0), times)
    assert not flatten_in_window(utc(2026, 12, 12, 16, 0), utc(2026, 12, 12, 17, 0), times)  # Saturday


def test_scan_outside_kill_zone_logs_skipped_session_without_llm(scan_env, monkeypatch):
    eng, state, d, store = scan_env
    eng.s.kill_zones_enabled = True
    monkeypatch.setattr("finagent.engine.now_utc", lambda: utc(2026, 12, 8, 18, 1))   # 13:01 NY
    eng._scan_symbol("XAUUSDT", None)
    rows = store.query("SELECT decision, reason FROM signals")
    assert [r["decision"] for r in rows] == ["skipped_session"]
    assert eng.llm.calls == 0 and store.query("SELECT COUNT(*) AS n FROM trades")[0]["n"] == 0


def test_scan_inside_kill_zone_trades(scan_env, monkeypatch):
    eng, state, d, store = scan_env
    eng.s.kill_zones_enabled = True
    monkeypatch.setattr("finagent.engine.now_utc", lambda: utc(2026, 12, 8, 13, 1))   # 08:01 NY
    eng._scan_symbol("XAUUSDT", None)
    assert store.query("SELECT decision FROM signals")[0]["decision"] == "taken"


def test_crypto_is_not_gated_by_default(scan_env, monkeypatch):
    eng, state, d, store = scan_env
    eng.s.kill_zones_enabled = True                          # default SESSION_SYMBOLS = XAUUSDT only
    monkeypatch.setattr("finagent.engine.now_utc", lambda: utc(2026, 12, 8, 18, 1))   # outside any zone
    eng._scan_symbol("BTCUSDT", None)
    assert store.query("SELECT decision FROM signals")[0]["decision"] == "taken"
    eng.flatten_job()                                        # and not time-stopped either
    assert store.query("SELECT status FROM trades")[0]["status"] == "open"


def test_flatten_job_closes_open_trades_as_time_exit(scan_env, monkeypatch):
    eng, state, d, store = scan_env
    eng.s.kill_zones_enabled, eng.s.session_symbols = True, "BTCUSDT"
    monkeypatch.setattr("finagent.engine.now_utc", lambda: utc(2026, 12, 8, 13, 1))
    eng._scan_symbol("BTCUSDT", None)                       # opens one trade on the SimBroker
    assert store.query("SELECT status FROM trades")[0]["status"] == "open"
    eng.flatten_job()
    t = store.query("SELECT status, exit_reason, exit_slippage_bps FROM trades")[0]
    assert t["status"] == "closed" and t["exit_reason"] == "time" and t["exit_slippage_bps"] is None
    assert any(p[0] == "trade_closed" for p in d.posts)
    eng.flatten_job()                                        # nothing left open: no-op
