import numpy as np
import pandas as pd
import pytest

from finagent.config import Settings
from finagent.store.db import Store


@pytest.fixture
def settings(monkeypatch):
    for k in ("PAGE_ID", "ACCESS_TOKEN", "OPEN_ROUTER_KEY", "TELEGRAM_BOT_TOKEN", "BINANCE_TESTNET_KEY"):
        monkeypatch.delenv(k, raising=False)
    return Settings(_env_file=None, TIMEZONE="Asia/Manila", MODE="paper", KILL_ZONES_ENABLED="false")


@pytest.fixture
def store():
    s = Store(":memory:")
    yield s
    s.close()


def make_df(closes, spread=0.5, start="2025-01-01"):
    closes = np.asarray(closes, dtype=float)
    opens = np.concatenate([[closes[0]], closes[:-1]])
    highs = np.maximum(opens, closes) + spread
    lows = np.minimum(opens, closes) - spread
    t = pd.date_range(start, periods=len(closes), freq="1h", tz="UTC")
    return pd.DataFrame({"time": t, "open": opens, "high": highs, "low": lows, "close": closes, "volume": 1.0})
