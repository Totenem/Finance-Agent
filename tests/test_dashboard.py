from datetime import datetime, timezone

from finagent.publish.telegram import CommandListener
from finagent.stats import dashboard_html, period_starts, period_stats

NOW = datetime(2026, 12, 3, 4, 0, tzinfo=timezone.utc)  # Thu Dec 3 12:00 in Manila


def add(store, tid, closed_day, pnl, r):
    store.insert("trades", {"trade_id": tid, "symbol": "BTCUSDT", "status": "closed", "closed_day": closed_day,
                            "pnl_abs": pnl, "r_multiple": r})


def test_period_starts_are_calendar_based():
    s = period_starts(NOW, "Asia/Manila")
    assert s == {"today": "2026-12-03", "week": "2026-11-30", "month": "2026-12-01", "all": None}


def test_period_stats_counts_and_winrate(store):
    add(store, "a", "2026-12-03", 100.0, 1.0)
    add(store, "b", "2026-12-03", -50.0, -1.0)
    add(store, "c", "2026-12-03", -1.0, -0.02)       # breakeven
    add(store, "d", "2026-12-01", 200.0, 2.0)         # this month, not today
    add(store, "e", "2026-11-20", -30.0, -1.0)        # last month
    t = period_stats(store, "today", "2026-12-03")
    assert (t.trades, t.wins, t.losses, t.breakeven) == (3, 1, 1, 1)
    assert round(t.pnl, 2) == 49.0 and round(t.win_rate) == 33
    assert period_stats(store, "month", "2026-12-01").trades == 4
    assert period_stats(store, "all", None).trades == 5
    assert period_stats(store, "x", "2027-01-01").win_rate is None


def test_dashboard_html(store):
    add(store, "a", "2026-12-03", 100.0, 1.0)
    out = dashboard_html(store, "Asia/Manila", NOW, 10100.0)
    for needle in ("📊 <b>Dashboard</b>", "<b>TODAY</b>", "THIS WEEK", "THIS MONTH", "ALL-TIME", "P&amp;L",
                   "<code>+$100.00</code>", "Win rate <b>100%</b>", "$10,100.00"):
        assert needle in out
    empty = dashboard_html(store, "Asia/Manila", datetime(2027, 6, 1, tzinfo=timezone.utc), 1.0, ("today",))
    assert "Win rate <b>n/a</b>" in empty


class FakeTG:
    chat_id = "42"
    def __init__(self): self.sent = []
    def send(self, text): self.sent.append(text)


def test_listener_only_answers_owner_chat():
    tg = FakeTG()
    seen = []
    l = CommandListener(tg, lambda cmd: seen.append(cmd) or f"reply {cmd}")
    l.handle_update({"update_id": 1, "message": {"chat": {"id": 999}, "text": "/stats"}})     # stranger
    l.handle_update({"update_id": 2, "message": {"chat": {"id": 42}, "text": "hello"}})       # not a command
    l.handle_update({"update_id": 3, "message": {"chat": {"id": 42}, "text": "/Week@MyBot"}})  # owner
    assert seen == ["/week"] and tg.sent == ["reply /week"]


def test_engine_commands(settings, store):
    from finagent.broker.sim import SimBroker
    from finagent.engine import Engine
    e = Engine(settings, store, SimBroker(), None, None)
    assert "<b>TODAY</b>" in e.handle_command("/today") and "THIS WEEK" not in e.handle_command("/today")
    assert "ALL-TIME" in e.handle_command("/stats")
    assert "/today" in e.handle_command("/help")
    assert e.handle_command("/unknown") is None


def test_trade_open_is_published_to_facebook_too(settings, store):
    from finagent.broker.sim import SimBroker
    from finagent.engine import Engine
    from finagent.llm.schemas import SetupVerdict
    from finagent.strategy.indicators import Setup

    class Rec:
        def __init__(self): self.calls = []
        def publish(self, kind, key, text, facebook=True): self.calls.append((kind, facebook, text))

    d = Rec()
    e = Engine(settings, store, SimBroker(), None, d)
    setup = Setup("ETHUSDT", "long", 100.0, 98.0, 106.0, "smc", "sweep", "1h", "4h", "bull")
    e._open_trade(setup, 50.0, 100.0, 10000.0, SetupVerdict(decision="take", news_bias="bullish", confidence=0.8), "m", "h")
    kind, facebook, text = d.calls[0]
    assert kind == "trade_open" and facebook is True and "LONG · ETHUSDT" in text
