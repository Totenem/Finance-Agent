"""SQLite store: trades dataset, signals (incl. skipped), posts, LLM calls."""
from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

SCHEMA = """
CREATE TABLE IF NOT EXISTS trades (
  trade_id TEXT PRIMARY KEY,
  opened_at TEXT, closed_at TEXT, duration_min REAL,
  market TEXT, symbol TEXT, broker TEXT, mode TEXT,
  side TEXT, strategy_tag TEXT, setup_detail TEXT,
  timeframe_entry TEXT, timeframe_htf TEXT,
  entry_price REAL, sl_price REAL, tp_price REAL, exit_price REAL, exit_reason TEXT,
  size REAL, risk_pct REAL, risk_amount REAL, fees REAL,
  pnl_abs REAL, pnl_pct REAL, r_multiple REAL, mae REAL, mfe REAL, rr_planned REAL,
  news_bias TEXT, news_headlines_hash TEXT,
  llm_model TEXT, llm_confidence REAL, llm_reason TEXT,
  equity_before REAL, equity_after REAL,
  status TEXT NOT NULL DEFAULT 'open',
  day TEXT, closed_day TEXT,        -- local-timezone calendar days (open / close)
  notes TEXT
);
CREATE INDEX IF NOT EXISTS idx_trades_symbol_day ON trades(symbol, day);

CREATE TABLE IF NOT EXISTS signals (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  ts TEXT NOT NULL, symbol TEXT NOT NULL, side TEXT, strategy_tag TEXT, setup_detail TEXT,
  entry REAL, sl REAL, tp REAL, rr REAL,
  decision TEXT NOT NULL,          -- taken | skipped_llm | skipped_risk | skipped_cap | no_setup
  reason TEXT, llm_model TEXT, llm_confidence REAL, news_bias TEXT
);

CREATE TABLE IF NOT EXISTS posts (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  ts TEXT NOT NULL, kind TEXT NOT NULL, channel TEXT NOT NULL,
  dedupe_key TEXT, body TEXT, status TEXT NOT NULL, external_id TEXT, error_id TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_posts_dedupe ON posts(channel, dedupe_key) WHERE status='sent';

CREATE TABLE IF NOT EXISTS llm_calls (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  ts TEXT NOT NULL, purpose TEXT, model TEXT, ok INTEGER, latency_ms INTEGER,
  prompt_hash TEXT, error TEXT
);

CREATE TABLE IF NOT EXISTS kv (k TEXT PRIMARY KEY, v TEXT);
"""


SCHEMA_VERSION = "2"

# Shared market/catalyst/technical context captured for BOTH taken trades and skipped setups.
CONTEXT_COLS = {
    "rules_version": "TEXT", "session": "TEXT", "regime": "TEXT",
    "btc_trend": "TEXT", "btc_ret_1h": "REAL", "btc_structure_break": "INTEGER",
    "catalyst_headline": "TEXT", "catalyst_source": "TEXT", "catalyst_ts": "TEXT", "news_age_min": "REAL",
    "llm_sentiment": "REAL", "headlines_json": "TEXT",
    "level_price": "REAL", "level_kind": "TEXT", "level_dist_atr": "REAL",
    "px_at_news": "REAL", "level_dist_at_news_atr": "REAL", "atr_at_entry": "REAL",
    "sl_dist_pct": "REAL", "tp_dist_pct": "REAL",
}
TRADE_COLS = {
    **CONTEXT_COLS,
    "intended_entry": "REAL", "slippage_bps": "REAL", "spread_bps_entry": "REAL", "exit_slippage_bps": "REAL",
}
SIGNAL_COLS = {
    **CONTEXT_COLS,
    "setup_key": "TEXT", "setup_time": "TEXT",
    # missed-trade follow-up: what would have happened 1h / 4h later
    "px_1h": "REAL", "px_4h": "REAL", "hyp_r_1h": "REAL", "hyp_r_4h": "REAL",
    "hyp_mfe_r": "REAL", "hyp_mae_r": "REAL", "hyp_result": "TEXT",
    "followup_1h_done": "INTEGER DEFAULT 0", "followup_4h_done": "INTEGER DEFAULT 0",
}


class Store:
    def __init__(self, path: str):
        if path != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.path = path
        self._conn = sqlite3.connect(path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.executescript(SCHEMA)
        self.migrate()

    def migrate(self) -> None:
        """Additive, idempotent migration: safe on a fresh DB and on an existing v1 DB (no data loss)."""
        for table, cols in (("trades", TRADE_COLS), ("signals", SIGNAL_COLS)):
            have = {r[1] for r in self._conn.execute(f"PRAGMA table_info({table})")}
            for name, typ in cols.items():
                if name not in have:
                    self._conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {typ}")
        self._conn.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_signals_setup ON signals(setup_key) WHERE setup_key IS NOT NULL")
        self._conn.commit()
        self.set_kv("schema_version", SCHEMA_VERSION)

    @contextmanager
    def tx(self) -> Iterator[sqlite3.Connection]:
        try:
            yield self._conn
            self._conn.commit()
        except Exception:
            self._conn.rollback()
            raise

    def insert(self, table: str, row: dict[str, Any]) -> int:
        cols = ", ".join(row)
        qs = ", ".join("?" for _ in row)
        with self.tx() as c:
            cur = c.execute(f"INSERT INTO {table} ({cols}) VALUES ({qs})", list(row.values()))
            return cur.lastrowid or 0

    def update(self, table: str, key_col: str, key: Any, row: dict[str, Any]) -> None:
        sets = ", ".join(f"{k}=?" for k in row)
        with self.tx() as c:
            c.execute(f"UPDATE {table} SET {sets} WHERE {key_col}=?", [*row.values(), key])

    def query(self, sql: str, params: tuple | list = ()) -> list[sqlite3.Row]:
        return list(self._conn.execute(sql, params).fetchall())

    def get_kv(self, k: str, default: str | None = None) -> str | None:
        rows = self.query("SELECT v FROM kv WHERE k=?", (k,))
        return rows[0]["v"] if rows else default

    def set_kv(self, k: str, v: str) -> None:
        with self.tx() as c:
            c.execute("INSERT INTO kv(k,v) VALUES(?,?) ON CONFLICT(k) DO UPDATE SET v=excluded.v", (k, v))

    def close(self) -> None:
        self._conn.close()
