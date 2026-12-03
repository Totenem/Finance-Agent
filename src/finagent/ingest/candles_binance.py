"""Candles from Binance USDT-M futures public klines (no key needed)."""
from __future__ import annotations

import httpx
import pandas as pd

CANDLE_BASE_URL = "https://fapi.binance.com"
COLS = ["open_time", "open", "high", "low", "close", "volume", "close_time", "qv", "trades", "tb", "tq", "ignore"]


def klines_to_df(raw: list[list]) -> pd.DataFrame:
    df = pd.DataFrame(raw, columns=COLS)
    for c in ("open", "high", "low", "close", "volume"):
        df[c] = df[c].astype(float)
    df["time"] = pd.to_datetime(df["open_time"], unit="ms", utc=True)
    return df[["time", "open", "high", "low", "close", "volume"]].reset_index(drop=True)


def fetch_klines(symbol: str, interval: str, limit: int = 500, base_url: str = CANDLE_BASE_URL,
                 client: httpx.Client | None = None) -> pd.DataFrame:
    own = client is None
    client = client or httpx.Client(timeout=15)
    try:
        r = client.get(f"{base_url}/fapi/v1/klines", params={"symbol": symbol, "interval": interval, "limit": limit})
        r.raise_for_status()
        return klines_to_df(r.json())
    finally:
        if own:
            client.close()


def drop_unclosed(df: pd.DataFrame, interval_minutes: int) -> pd.DataFrame:
    """Remove the still-forming last candle."""
    now = pd.Timestamp.now(tz="UTC")
    if len(df) and df["time"].iloc[-1] + pd.Timedelta(minutes=interval_minutes) > now:
        return df.iloc[:-1].reset_index(drop=True)
    return df
