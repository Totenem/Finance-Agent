"""CLI: run | health | replay | export | check | news-now | scan-now | recap-now | test-telegram | test-facebook"""
from __future__ import annotations

import argparse
import logging
import sys
from datetime import datetime, timezone

from .config import TRADE_SYMBOLS, get_settings
from .engine import Engine, build_broker, replay
from .llm.client import LLMClient
from .logging_setup import setup_logging
from .publish.dispatcher import Dispatcher
from .publish.facebook import FacebookPublisher
from .publish.shortener import Shortener
from .publish.telegram import CommandListener, TelegramPublisher
from .scheduler import build_scheduler
from .store.db import Store
from .store.export import export_table

log = logging.getLogger("finagent")


def build_engine() -> Engine:
    s = get_settings()
    store = Store(s.db_path)
    d = Dispatcher(s, store, TelegramPublisher(s.telegram_bot_token, s.telegram_chat_id),
                   FacebookPublisher(s.page_id, s.access_token), Shortener().shorten)
    return Engine(s, store, build_broker(s), LLMClient(s, store), d)


def cmd_run(_a) -> int:
    e = build_engine()
    s = e.s
    log.info("starting finagent mode=%s broker=%s tz=%s auto_publish=%s llm=%s telegram=%s facebook=%s",
             s.mode, e.broker.name, s.timezone, s.auto_publish, e.llm.enabled, e.d.telegram.enabled,
             e.d.facebook.enabled)
    if s.mode == "live" and not s.live_unlocked:
        log.error("MODE=live but LIVE_CONFIRM missing: trading blocked")
    e.store.set_kv("last_tick", datetime.now(timezone.utc).isoformat())
    e.heartbeat_job()
    if e.d.telegram.enabled:
        CommandListener(e.d.telegram, e.handle_command).start()
    build_scheduler(e).start()
    return 0


def cmd_health(_a) -> int:
    try:
        s = get_settings()
        store = Store(s.db_path)
        tick = store.get_kv("last_tick")
        if not tick:
            print("no heartbeat yet")
            return 1
        age = (datetime.now(timezone.utc) - datetime.fromisoformat(tick)).total_seconds()
        print(f"last tick {age:.0f}s ago")
        return 0 if age < 300 else 1
    except Exception as exc:
        print(f"health check error: {type(exc).__name__}")
        return 1


def cmd_replay(a) -> int:
    s = get_settings()
    store = Store(a.db)
    total = 0.0
    for sym in TRADE_SYMBOLS:
        r = replay(sym, s, store, a.days, sessions=False if a.no_sessions else None)
        total += r["pnl"]
        print(f"{r['symbol']}: trades={r['trades']} wins={r['wins']} pnl={r['pnl']:.2f}")
    print(f"total pnl {total:.2f}; dataset: {export_table(store, 'trades', s.export_dir)}")
    return 0


def cmd_export(_a) -> int:
    s = get_settings()
    store = Store(s.db_path)
    for t in ("trades", "signals", "posts"):
        print(export_table(store, t, s.export_dir))
    return 0


def cmd_check(_a) -> int:
    """Verify credentials/connectivity without printing any secret."""
    s = get_settings()
    ok = True
    def line(name, good, detail=""):
        nonlocal ok
        ok = ok and good
        print(f"[{'OK' if good else 'FAIL'}] {name} {detail}")
    line("OpenRouter key+model set", bool(s.openrouter_key and s.model_chain), f"models={len(s.model_chain)}")
    line("Telegram set", bool(s.telegram_bot_token and s.telegram_chat_id))
    line("Facebook set", bool(s.page_id and s.access_token), f"auto_publish={s.auto_publish}")
    if s.access_token and s.meta_app_id and s.meta_app_secret:
        import httpx
        try:
            r = httpx.get("https://graph.facebook.com/debug_token", timeout=15, params={
                "input_token": s.access_token, "access_token": f"{s.meta_app_id}|{s.meta_app_secret}"})
            d = r.json().get("data", {})
            exp = d.get("expires_at", 0)
            when = "never" if exp == 0 else datetime.fromtimestamp(exp, tz=timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
            line("Facebook token valid", bool(d.get("is_valid")), f"expires={when}")
            line("Facebook token is a PAGE token", d.get("type") == "PAGE", f"type={d.get('type')}")
            line("Facebook token belongs to PAGE_ID", str(d.get("profile_id")) == s.page_id)
            line("Facebook token can post", "pages_manage_posts" in d.get("scopes", []),
                 f"scopes={','.join(d.get('scopes', []))}")
        except Exception as exc:
            line("Facebook token inspection", False, type(exc).__name__)
    line("Binance keys set", bool(s.binance_key and s.binance_secret))
    if s.binance_key and s.binance_secret:
        from .broker.binance_testnet import BinanceTestnet
        try:
            b = BinanceTestnet(s)
            syms = b.symbols()
            for sym in TRADE_SYMBOLS:
                line(f"testnet lists {sym}", sym in syms)
            line("testnet balance readable", True, f"USDT={b.equity():,.2f}")
        except Exception as exc:
            line("Binance testnet", False, str(exc)[:200])
    return 0 if ok else 1


def cmd_test_order(a) -> int:
    """Open a tiny position on the Binance TESTNET with SL/TP, show the protective orders, then flatten."""
    from .broker.binance_testnet import BinanceTestnet
    from .broker.binance_testnet import round_step
    s = get_settings()
    if s.mode != "paper":
        print("refusing: MODE is not paper")
        return 2
    b = BinanceTestnet(s)
    sym = a.symbol
    px = b.price(sym)
    f = b._flt(sym)
    qty = round_step(max(150.0 / px, f["min_qty"]), f["step"])
    try:
        pos = b.open(sym, "long", qty, px, px * 0.98, px * 1.02, "TESTORDER")
        print(f"opened {sym} qty={pos.size} entry={pos.entry:g}")
        for o in b.open_orders(sym):
            print(f"  protective order: {o.get('orderType') or o.get('type')} side={o.get('side')} trigger={o.get('triggerPrice') or o.get('stopPrice')}")
    finally:
        b.flatten(sym)
        print("flattened; open orders left:", len(b.open_orders(sym)))
    return 0


def cmd_facebook_token(_a) -> int:
    """Swap a fresh short-lived user token for a non-expiring PAGE token and write it into .env."""
    import getpass
    import httpx
    from pathlib import Path
    s = get_settings()
    if not (s.meta_app_id and s.meta_app_secret and s.page_id):
        print("META_APP_ID, META_APP_SECRET and PAGE_ID must be set in .env first")
        return 2
    env_path = Path(".env")
    if not env_path.exists():
        print("mount .env into the container: docker compose run --rm -it -v ./.env:/app/.env bot python -m finagent.main facebook-token")
        return 2
    short = getpass.getpass("Paste the short-lived USER token from Graph API Explorer (hidden): ").strip()
    g = "https://graph.facebook.com"
    r = httpx.get(f"{g}/oauth/access_token", timeout=20, params={
        "grant_type": "fb_exchange_token", "client_id": s.meta_app_id, "client_secret": s.meta_app_secret,
        "fb_exchange_token": short})
    if r.status_code != 200:
        print("exchange failed:", r.json().get("error", {}).get("message", r.status_code))
        return 1
    long_user = r.json()["access_token"]
    r = httpx.get(f"{g}/{s.page_id}", timeout=20, params={"fields": "access_token,name", "access_token": long_user})
    page = r.json()
    if r.status_code != 200 or "access_token" not in page:
        print("could not get a Page token (are you an admin of this Page, with pages_show_list granted?):",
              page.get("error", {}).get("message", r.status_code))
        return 1
    d = httpx.get(f"{g}/debug_token", timeout=20, params={
        "input_token": page["access_token"], "access_token": f"{s.meta_app_id}|{s.meta_app_secret}"}).json()["data"]
    if d.get("type") != "PAGE" or not d.get("is_valid"):
        print("unexpected token type/validity:", d.get("type"), d.get("is_valid"))
        return 1
    lines = env_path.read_text(encoding="utf-8").splitlines()
    out, done = [], False
    for ln in lines:
        if ln.startswith("ACCESS_TOKEN="):
            out.append("ACCESS_TOKEN=" + page["access_token"])
            done = True
        else:
            out.append(ln)
    if not done:
        out.append("ACCESS_TOKEN=" + page["access_token"])
    env_path.write_text("\n".join(out) + "\n", encoding="utf-8")
    exp = d.get("expires_at", 0)
    print(f"OK: wrote new Page token for '{page.get('name')}' to .env; expires: {'never' if exp == 0 else exp}")
    print("Now restart the bot: docker compose up -d")
    return 0


def cmd_news(a) -> int:
    build_engine().news_job(a.slot)
    return 0


def cmd_stats(a) -> int:
    e = build_engine()
    text = e.handle_command(a.period)
    from .publish.formatter import to_plain
    print(to_plain(text or ""))
    if a.send:
        e.d.telegram.send(text or "")
    return 0


def cmd_report(a) -> int:
    e = build_engine()
    text = e.report_job(a.period, notify=a.send)
    from .publish.formatter import to_plain
    print(to_plain(text))
    return 0


def cmd_scan(_a) -> int:
    build_engine().scan_job()
    return 0


def cmd_recap(_a) -> int:
    build_engine().recap_job()
    return 0


def cmd_test_telegram(_a) -> int:
    e = build_engine()
    print("message id:", e.d.telegram.send("✅ finagent test message"))
    return 0


def cmd_test_facebook(a) -> int:
    e = build_engine()
    if not a.yes:
        print("This posts publicly to your Facebook Page. Re-run with --yes to confirm.")
        return 2
    print("post id:", e.d.facebook.send("finagent connection test (demo bot). Please ignore."))
    return 0


def cli(argv: list[str] | None = None) -> int:
    setup_logging()
    p = argparse.ArgumentParser(prog="finagent")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("run").set_defaults(fn=cmd_run)
    sub.add_parser("health").set_defaults(fn=cmd_health)
    r = sub.add_parser("replay")
    r.add_argument("--days", type=int, default=40)
    r.add_argument("--db", default="data/backtest.db")
    r.add_argument("--no-sessions", action="store_true", help="ignore kill zones / time-stop (A/B comparison)")
    r.set_defaults(fn=cmd_replay)
    sub.add_parser("export").set_defaults(fn=cmd_export)
    sub.add_parser("check").set_defaults(fn=cmd_check)
    n = sub.add_parser("news-now")
    n.add_argument("--slot", type=int, choices=[0, 1], default=0)
    n.set_defaults(fn=cmd_news)
    o = sub.add_parser("test-order")
    o.add_argument("--symbol", default="BTCUSDT")
    o.set_defaults(fn=cmd_test_order)
    st = sub.add_parser("stats-now")
    st.add_argument("--period", default="/stats", choices=["/stats", "/today", "/week", "/month"])
    st.add_argument("--send", action="store_true", help="also send to Telegram")
    st.set_defaults(fn=cmd_stats)
    sub.add_parser("facebook-token").set_defaults(fn=cmd_facebook_token)
    rp = sub.add_parser("report")
    rp.add_argument("--period", default="week", choices=["week", "month"])
    rp.add_argument("--send", action="store_true", help="also send the headline to Telegram")
    rp.set_defaults(fn=cmd_report)
    sub.add_parser("scan-now").set_defaults(fn=cmd_scan)
    sub.add_parser("recap-now").set_defaults(fn=cmd_recap)
    sub.add_parser("test-telegram").set_defaults(fn=cmd_test_telegram)
    f = sub.add_parser("test-facebook")
    f.add_argument("--yes", action="store_true")
    f.set_defaults(fn=cmd_test_facebook)
    args = p.parse_args(argv)
    return args.fn(args)


if __name__ == "__main__":
    sys.exit(cli())
