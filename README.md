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
| every 5 min | Detect closed trades, write dataset row, post the trade result |
| 20:00 | Daily recap (trades, P&L, win rate, skipped symbols) |
| 06:00 | Telegram heartbeat |

Facebook posts only go out when `AUTO_PUBLISH=true`. Otherwise they are logged and stored as `dry_run`.
Telegram always receives a copy (plus trade-open alerts and error alerts with an `ERR-xxxx` id).

## Telegram commands (your chat only; other chats are ignored)

`/today` `/week` `/month` `/stats` show trades, W/L/BE, win rate, P&L and average R. `/help` lists them.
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

## Safety

- `MODE=paper` only. Live is blocked unless `MODE=live` **and** `LIVE_CONFIRM` is set, and the Binance adapter refuses live anyway.
- Kill switch: set kv `kill_switch=1` in the DB to stop new trades.
- Risk gate (code, not LLM): 1% risk, min RR 2, 1 trade/symbol/day, daily loss cap 3%, fee-aware minimum stop.
- Secrets only in `.env` (gitignored, excluded from the image via .dockerignore).

## Caveat

No proven edge. Rule-only replay on recent data was roughly break-even to negative on a small sample. Treat the
paper phase as an experiment and read the dataset before trusting it with anything real.
