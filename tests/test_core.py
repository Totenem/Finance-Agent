import json
from datetime import datetime, timezone

import pytest

from finagent.broker.binance_testnet import round_step, sign
from finagent.broker.sim import SimBroker
from finagent.llm.client import extract_json
from finagent.publish import formatter
from finagent.publish.dispatcher import Dispatcher
from finagent.risk.manager import RiskManager, local_day, position_size
from finagent.store.export import export_table
from finagent.strategy.indicators import Setup


def make_setup(**kw):
    base = dict(symbol="BTCUSDT", side="long", entry=100.0, sl=98.0, tp=106.0, tag="smc", detail="sweep",
                tf_entry="1h", tf_htf="4h", htf_bias="bull")
    base.update(kw)
    return Setup(**base)


def test_position_size_risks_exact_amount():
    size, risk = position_size(10000, 1.0, 100.0, 98.0)
    assert risk == 100.0 and size == pytest.approx(50.0)
    assert size * 2.0 == pytest.approx(risk)


def test_setup_rr():
    assert make_setup().rr == pytest.approx(3.0)
    assert make_setup(side="short", entry=100, sl=102, tp=96).rr == pytest.approx(2.0)


def test_risk_rules(settings, store):
    rm = RiskManager(settings, store)
    assert rm.check(make_setup(), 10000).allowed
    assert not rm.check(make_setup(tp=101.0), 10000).allowed  # rr 0.5 < 2
    store.set_kv("kill_switch", "1")
    assert rm.check(make_setup(), 10000).reason == "kill switch on"
    store.set_kv("kill_switch", "0")
    store.insert("trades", {"trade_id": "t1", "symbol": "BTCUSDT", "day": rm.day_key(), "status": "open"})
    assert rm.check(make_setup(), 10000).reason == "already traded this symbol today"
    assert rm.check(make_setup(symbol="ETHUSDT"), 10000).allowed  # per-symbol cap


def test_daily_loss_cap(settings, store):
    rm = RiskManager(settings, store)
    store.insert("trades", {"trade_id": "t1", "symbol": "ETHUSDT", "day": rm.day_key(), "closed_day": rm.day_key(),
                            "status": "closed", "pnl_abs": -400.0})
    assert rm.check(make_setup(symbol="SOLUSDT"), 10000).reason == "daily loss cap reached"


def test_live_mode_locked(store):
    from finagent.config import Settings
    s = Settings(_env_file=None, MODE="live")
    assert not s.live_unlocked
    assert RiskManager(s, store).check(make_setup(), 10000).allowed is False


def test_local_day_uses_timezone():
    ts = datetime(2025, 1, 1, 20, 0, tzinfo=timezone.utc)  # 04:00 next day in Manila
    assert local_day(ts, "Asia/Manila") == "2025-01-02"
    assert local_day(ts, "UTC") == "2025-01-01"


def test_extract_json_variants():
    assert extract_json('{"a":1}') == {"a": 1}
    assert extract_json('```json\n{"a":2}\n```') == {"a": 2}
    assert extract_json('Sure! Here: {"a":3} hope it helps') == {"a": 3}
    with pytest.raises(json.JSONDecodeError):
        extract_json("no json here")


def test_binance_helpers():
    assert round_step(0.123456, 0.001) == 0.123
    assert round_step(1234.56, 0.1) == 1234.5
    sig = sign("secret", "a=1&b=2")
    assert len(sig) == 64 and sig == sign("secret", "a=1&b=2")


def test_news_post_format():
    sections = [(m, [{"title": f"{m} h{i} & <co>", "summary": "s", "link": f"http://x/{m}{i}?a=1&b=2",
                      "source": "FXStreet"} for i in (1, 2)])
                for m in ("forex", "stocks")]
    text = formatter.news_post("Mon Jan 01, 2025", sections)
    assert text.count("↳") == 4 and text.count('">Read</a>') == 4
    assert "<b>FOREX</b>" in text and "<b>STOCKS</b>" in text and "not financial advice" in text
    assert "<b>1. forex h1 &amp; &lt;co&gt;</b>" in text           # titles are escaped
    assert 'href="http://x/forex1?a=1&amp;b=2"' in text           # links are escaped
    plain = formatter.to_plain(text)
    assert "<" not in plain.replace("<co>", "") and "http://x/forex1?a=1&b=2" in plain and "Read" not in plain


def trade_row(pnl, r):
    return {"symbol": "BTCUSDT", "side": "long", "setup_detail": "sweep", "strategy_tag": "smc", "news_bias": "bullish",
            "entry_price": 100, "exit_price": 104, "sl_price": 98, "tp_price": 104, "pnl_abs": pnl,
            "r_multiple": r, "duration_min": 135}


def test_trade_post_and_recap():
    win = formatter.trade_closed_post(trade_row(200.0, 2.0))
    assert "✅ <b>CLOSED (WIN) · BTCUSDT LONG</b>" in win and "<code>+$200.00</code>" in win
    assert "<b>Dur:</b> 2h 15m" in win and "(SMC)" in win and "News:</b> Bullish" in win and "paper execution" in win
    assert "P&amp;L" in win
    assert "❌" in formatter.trade_closed_post(trade_row(-100.0, -1.0))
    be = formatter.trade_closed_post({**trade_row(-2.0, -0.04), "duration_min": 0})
    assert "⚪ <b>CLOSED (BE)" in be and "<b>Dur:</b> 0m" in be
    recap = formatter.recap_post("d", [trade_row(200.0, 2.0)], 1, ["XAUUSDT (llm skip)"], 5, 3, 350.0)
    assert "win rate 60%" in recap and "<code>+$200.00</code>" in recap and "Skipped" in recap


def test_trade_open_post():
    t = formatter.trade_open_post("ETHUSDT", "long", 1603.57, 1587.53, 1635.64, 2.0, "e2e-test", "neutral")
    assert t.startswith("🟢 <b>LONG · ETHUSDT</b> @ <code>1603.57</code>")
    assert "<b>RR:</b> 2.0" in t and "<b>News:</b> Neutral" in t
    assert formatter.trade_open_post("X", "short", 1, 2, 0.5, 2, "d", "").startswith("🔴")


def test_sim_broker_sl_tp():
    import pandas as pd
    from tests.conftest import make_df  # noqa
    b = SimBroker()
    t0 = datetime(2025, 1, 1, 0, 0, tzinfo=timezone.utc)
    pos = b.open("BTCUSDT", "long", 1.0, 100, 98, 104, "x")
    pos.opened_at = t0
    df = make_df([100, 101, 103, 105], spread=0.2)
    assert b.check_candles(pos, df).exit_reason == "tp"
    df2 = make_df([100, 99, 97, 105], spread=0.2)
    assert b.check_candles(pos, df2).exit_reason == "sl"


def test_export_trades_csv(store, tmp_path):
    store.insert("trades", {"trade_id": "a", "symbol": "BTCUSDT", "status": "closed", "pnl_abs": 5.0})
    p = export_table(store, "trades", str(tmp_path))
    text = p.read_text()
    assert "trade_id" in text.splitlines()[0] and "pnl_abs" in text.splitlines()[0] and "BTCUSDT" in text


class FakePub:
    def __init__(self, channel, enabled=True, fail=False):
        self.channel, self.enabled, self.fail, self.sent = channel, enabled, fail, []

    def send(self, text):
        if self.fail:
            raise RuntimeError("boom")
        self.sent.append(text)
        return "id1"


def test_dispatcher_dry_run_and_dedupe(settings, store):
    tg, fb = FakePub("telegram"), FakePub("facebook")
    d = Dispatcher(settings, store, tg, fb)  # auto_publish False
    d.publish("news", "k1", "hello")
    d.publish("news", "k1", "hello")  # deduped
    assert tg.sent == ["hello"] and fb.sent == []  # telegram live, facebook dry-run
    rows = store.query("SELECT channel,status FROM posts ORDER BY id")
    assert [(r["channel"], r["status"]) for r in rows] == [("telegram", "sent"), ("facebook", "dry_run")]


def test_dispatcher_failure_alerts_with_error_id(settings, store):
    from finagent.config import Settings
    s = Settings(_env_file=None, AUTO_PUBLISH="true")
    tg, fb = FakePub("telegram"), FakePub("facebook", fail=True)
    Dispatcher(s, store, tg, fb).publish("news", "k2", "hi")
    row = store.query("SELECT status,error_id FROM posts WHERE channel='facebook'")[0]
    assert row["status"] == "failed" and row["error_id"].startswith("ERR-")
    assert any("failed" in m and row["error_id"] in m for m in tg.sent)


def test_rejects_stop_too_tight_for_fees(settings, store):
    rm = RiskManager(settings, store)
    tight = make_setup(entry=4000.0, sl=3998.4, tp=4010.0)  # 0.04% stop -> fees ~2R
    d = rm.check(tight, 10000)
    assert not d.allowed and "stop too tight" in d.reason
    assert rm.check(make_setup(entry=100.0, sl=98.0, tp=106.0), 10000).allowed  # 2% stop is fine


def test_google_news_title_suffix_stripped():
    import feedparser
    from finagent.ingest.news import parse_feed
    xml = ('<rss version="2.0"><channel><title>t</title><item><title>Gold rallies - Reuters</title>'
           '<link>http://x</link><source url="http://r">Reuters</source></item></channel></rss>')
    items = parse_feed("gold", feedparser.parse(xml))
    assert items[0].title == "Gold rallies" and items[0].source == "Reuters"


def test_gold_news_keyword_filter(monkeypatch):
    import feedparser
    from finagent.ingest import news
    xml = ('<rss version="2.0"><channel><title>t</title>'
           '<item><title>Gold holds near highs</title><link>http://a</link></item>'
           '<item><title>EUR/USD slips</title><link>http://b</link></item></channel></rss>')
    real_parse = feedparser.parse
    monkeypatch.setattr(news.feedparser, "parse", lambda *a, **k: real_parse(xml))
    titles = [i.title for i in news.fetch_news("gold")]
    assert titles == ["Gold holds near highs"]


def test_to_facebook_styles_and_shortens():
    html_text = ('<b>1. Gold &amp; USD</b>\nsummary\n↳ <i>FXStreet</i> · <a href="http://long.example/x?a=1&amp;b=2">Read</a>\n'
                 '• <b>P&amp;L:</b> <code>+$12.50</code>')
    seen = []
    out = formatter.to_facebook(html_text, lambda u: seen.append(u) or "https://is.gd/abc")
    assert seen == ["http://long.example/x?a=1&b=2"]                # unescaped before shortening
    assert "🔗 https://is.gd/abc" in out and "Read" not in out
    assert "𝟭. 𝗚𝗼𝗹𝗱 & 𝗨𝗦𝗗" in out and "𝘍𝘟𝘚𝘵𝘳𝘦𝘦𝘵" in out        # bold + italic unicode
    assert "𝗣&𝗟:" in out and "+$𝟷𝟸.𝟻𝟶" in out                      # code -> monospace digits, & unescaped
    assert "<" not in out and "&amp;" not in out


def test_shortener_fallbacks():
    import httpx
    from finagent.publish.shortener import Shortener
    long = "https://news.google.com/rss/articles/" + "x" * 200
    calls = []

    def handler(request):
        calls.append(request.url.host)
        if request.url.host == "is.gd":
            return httpx.Response(500, text="error")
        return httpx.Response(200, text="https://tinyurl.com/abc")

    s = Shortener(httpx.Client(transport=httpx.MockTransport(handler)))
    assert s.shorten(long) == "https://tinyurl.com/abc" and calls == ["is.gd", "tinyurl.com"]
    assert s.shorten(long) == "https://tinyurl.com/abc" and len(calls) == 2        # cached

    def boom(request):
        raise httpx.ConnectError("down")

    assert Shortener(httpx.Client(transport=httpx.MockTransport(boom))).shorten(long) == long  # never fails the post
