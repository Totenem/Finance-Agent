# Finance-Agent

Free, Docker-only trading bot. Rule-based **SMC + support/resistance** setups on XAUUSDT, BTCUSDT, ETHUSDT, SOLUSDT
(Binance **futures testnet**, demo money), filtered by free OpenRouter models reading RSS news. Max **1 trade per
symbol per day**. Every trade lands in a SQLite dataset (CSV export). Posts to a Facebook Page, mirrors to Telegram.

## Run

```
cp .env.example .env     # fill in values (never commit .env)
docker compose up -d     # starts the bot (scheduler + monitor), restarts automatically
docker compose logs -f bot
```

Everything (Python, deps, tests) lives in the image. No local Python needed.

## Schedule (TIMEZONE in .env, default Asia/Manila)

| When | What |
|---|---|
| 07:00 / 07:30 | News post A (Forex + Stocks), post B (Crypto + Gold): 2 headlines per market |
| every hour at :01 | Scan the 4 symbols for a setup, LLM filter, risk gate, place testnet order |
| 11:30 New York, Mon-Fri | Time-stop: close any open trade at market (`FLATTEN_TIMES`) |
| every 5 min | Detect closed trades, write dataset row, post the trade result |
| every 15 min | Missed-trade follow-up: fill what skipped setups would have done after 1h / 4h / 24h |
| Mon 08:00 | Write the weekly markdown report to `./reports/` (private) and send the headline to Telegram |
| 20:00 | Daily recap (trades, P&L, win rate, skipped symbols) |
| 06:00 | Telegram heartbeat |

Facebook posts only go out when `AUTO_PUBLISH=true`. Otherwise they are logged and stored as `dry_run`.
Telegram always receives a copy (plus trade-open alerts and error alerts with an `ERR-xxxx` id).

## Session rules (New York time, DST-aware)

Apply to **gold only** by default (`SESSION_SYMBOLS=XAUUSDT`); crypto trades around the clock, no time-stop.

- **Entries only inside kill zones** (`KILL_ZONES`, default London 02:00-05:00 and NY 07:00-10:00, Mon-Fri). A valid setup
  outside a zone is logged as `skipped_session` (no LLM call, still followed up as a missed trade) so the weekly report
  shows whether the filter helps.
- **Time-stop** (`FLATTEN_TIMES`, default `11:30`, before NY lunch): open trades are closed at market, `exit_reason = time`.
  Use `11:30,16:30` to add a second one, or an empty value to disable. `KILL_ZONES_ENABLED=false` turns the entry gate off.
- A/B on history: `replay --days 45` (rules on) vs `replay --days 45 --no-sessions`. The replay time-stop is approximate
  (exit at the close of the 1h candle containing the flatten time).

## Web dashboard (Django)

Pages: Overview (KPIs, equity curve, daily P&L, open positions), Trades (click a row for full context), Breakdown
(P&L by symbol / strategy / session / regime / sentiment / BTC trend / exit), Missed (skipped setups and what they would
have done), Reports (the weekly markdown files). Filters: 7d / 30d / 90d / all and rules version. Backtest rows never show.

```
# in .env: DASHBOARD_PASSWORD=<something long>   (optional DASHBOARD_PORT, default 8000)
docker compose up -d --build dashboard      # then open http://<server-ip>:8000  (any username, that password)
```

It is a separate container: reads the SQLite file and `reports/` **read-only**, has no `env_file` (never sees API keys),
and refuses to serve (503) if `DASHBOARD_PASSWORD` is empty. Basic auth over plain HTTP is fine on your LAN only; do not
port-forward it to the internet without HTTPS in front.

## Telegram commands (your chat only; other chats are ignored)

`/report` builds this week's markdown report on demand. `/today` `/week` `/month` `/stats` show trades, W/L/BE, win rate, P&L and average R. `/help` lists them.
Week = Monday to today, month = 1st to today, all in your TIMEZONE. Terminal equivalent:
`docker compose run --rm bot python -m finagent.main stats-now --period /stats --send`

## Facebook token (expires? run this)

`check` shows type/expiry of the Facebook token. A token from Graph API Explorer lasts ~1 hour; swap it for a
non-expiring Page token (run in PowerShell; the token is typed into a hidden prompt and written to `.env`):

```
docker compose run --rm -it -v ${PWD}/.env:/app/.env bot python -m finagent.main facebook-token
docker compose up -d --force-recreate
```

## Commands (run inside Docker)

```
docker compose run --rm bot python -m finagent.main check          # credentials + testnet symbols (no secrets printed)
docker compose run --rm bot python -m finagent.main news-now --slot 0|1
docker compose run --rm bot python -m finagent.main scan-now
docker compose run --rm bot python -m finagent.main recap-now
docker compose run --rm bot python -m finagent.main replay --days 45   # rule-only backtest -> data/backtest.db
docker compose run --rm bot python -m finagent.main export         # CSVs in ./exports (trades, signals, posts)
docker compose run --rm bot python -m finagent.main test-telegram
docker compose run --rm bot python -m finagent.main test-order --symbol BTCUSDT   # testnet order + SL/TP, then flatten
docker compose run --rm bot python -m finagent.main test-facebook --yes           # posts publicly to your Page
docker compose --profile tools run --rm test                       # unit tests
```

On Windows Git Bash, prefix with `MSYS_NO_PATHCONV=1` if you pass `/app/...` paths.
Use `-e DB_PATH=data/manual_test.db` for experiments so they don't touch the real dataset or daily post dedupe.

## Dataset

`trades` table / `exports/trades.csv`: trade_id, opened_at, closed_at, duration_min, market, symbol, broker, mode, side,
strategy_tag, setup_detail, timeframes, entry/sl/tp/exit price, exit_reason, size, risk_pct, risk_amount, fees, pnl_abs,
pnl_pct, r_multiple, mae, mfe (in R), rr_planned, news_bias, news_headlines_hash, llm_model, llm_confidence, llm_reason,
equity_before/after, day, closed_day. `signals` also records skipped setups and why (avoids survivorship bias).

## Dataset v2 (data dictionary)

Every taken trade (`trades`) **and every skipped setup** (`signals`, the missed-trade log) carries the same context.
A setup is evaluated and logged once (deduped on `setup_key`); a setup skipped only because the daily cap was
already used is logged as `skipped_cap` without an LLM call. If the LLM is down, the setup is retried on the next
scans and logged as `skipped_llm` after 3 failed attempts.

| Group | Columns |
|---|---|
| Version | `rules_version` (code constant `RULES_VERSION` in `config.py`) |
| Catalyst | `catalyst_headline`, `catalyst_source`, `catalyst_ts`, `news_age_min`, `llm_sentiment` (-1..+1), `news_bias`, `llm_confidence`, `headlines_json` (top 3 the LLM saw) |
| Technical | `timeframe_entry/htf`, `setup_detail`, `level_price`, `level_kind` (swept_low/high, support/resistance), `level_dist_atr` (now), `px_at_news` + `level_dist_at_news_atr` (when the headline broke), `atr_at_entry` |
| Execution | `intended_entry`, `entry_price`, `slippage_bps` (positive = worse), `spread_bps_entry`, `exit_slippage_bps` (vs planned SL/TP; empty for manual closes), `fees` |
| Risk / outcome | `sl_dist_pct`, `tp_dist_pct`, `rr_planned`, `mae`, `mfe` (in R), `r_multiple`, `pnl_abs`, `exit_reason` |
| Missed trades (`signals`) | `px_1h`, `px_4h`, `hyp_r_1h`, `hyp_r_4h`, `hyp_mfe_r`, `hyp_mae_r` (R vs the setup's stop), `hyp_result` = first touch of TP/SL within 24h (`tp_first` / `sl_first` / `neither`; same-candle ties count as SL) |
| Regime | `regime`: `trending` (Kaufman efficiency ratio >= 0.35 over 30 candles), `high_vol` (ATR above 85% of the last 100 values), else `ranging`; `session` (UTC): asia 00-07, london 07-13, london_ny_overlap 13-16, ny 16-21, off_hours 21-24, `weekend` Sat/Sun |
| BTC beta | `btc_trend` (1h EMA50 bias), `btc_ret_1h` (%), `btc_structure_break` (1 = BTC closed beyond its last swing against the trade side in the last 3 candles) |

Existing databases migrate in place on start (additive, no data loss; `kv.schema_version = 2`).

### Freeze policy (Q1 2027)

Change **nothing** in strategy, risk or LLM-prompt rules during a quarter. When you must, bump `RULES_VERSION`
(e.g. `2027Q2-v1`) in the same commit. Audits must never mix versions; the weekly report warns when a window does.

### Weekly report

`docker compose run --rm bot python -m finagent.main report --period week|month [--send]` writes `reports/<year>-W<nn>.md`
(or `<year>-<mm>.md`): summary and expectancy, breakdowns by symbol / strategy / session / regime / news bias /
sentiment / BTC beta / exit reason, execution quality, **missed-trade analysis by skip reason**, worst 3 trades with
their catalyst, and data-quality gaps. Reports are private (git-ignored, never posted). Backtest rows are excluded.

## Safety

- `MODE=paper` only. Live is blocked unless `MODE=live` **and** `LIVE_CONFIRM` is set, and the Binance adapter refuses live anyway.
- Kill switch: set kv `kill_switch=1` in the DB to stop new trades.
- Risk gate (code, not LLM): 1% risk, min RR 2, 1 trade/symbol/day, daily loss cap 3%, fee-aware minimum stop.
- Secrets only in `.env` (gitignored, excluded from the image via .dockerignore).

## Caveat

No proven edge. Rule-only replay on recent data was roughly break-even to negative on a small sample. Treat the
paper phase as an experiment and read the dataset before trusting it with anything real.
