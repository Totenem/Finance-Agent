"""Binance USDT-M futures testnet adapter (signed REST). Demo money only.

Entry = MARKET order; protection = STOP_MARKET + TAKE_PROFIT_MARKET with closePosition=true.
NOTE: Binance has been migrating conditional orders; `finagent check-binance` verifies the live
testnet behaviour (symbols, balance, order endpoints) before the bot is trusted.
"""
from __future__ import annotations

import hashlib
import hmac
import logging
import time
from datetime import datetime, timezone
from decimal import ROUND_DOWN, Decimal
from urllib.parse import urlencode

import httpx

from ..config import Settings
from .base import Broker, ClosedFill, OpenPosition

log = logging.getLogger(__name__)


def sign(secret: str, query: str) -> str:
    return hmac.new(secret.encode(), query.encode(), hashlib.sha256).hexdigest()


def round_step(value: float, step: float) -> float:
    d = Decimal(str(step))
    return float((Decimal(str(value)) / d).to_integral_value(rounding=ROUND_DOWN) * d)


class BinanceError(RuntimeError):
    pass


class BinanceTestnet(Broker):
    name = "binance_futures_testnet"

    def __init__(self, settings: Settings, client: httpx.Client | None = None):
        if settings.mode == "live":
            raise BinanceError("live trading is not implemented in this adapter (testnet only)")
        self.s = settings
        self.base = settings.binance_base_url.rstrip("/")
        self.http = client or httpx.Client(timeout=15)
        self._filters: dict[str, dict] = {}

    # --- low level ---
    def _req(self, method: str, path: str, params: dict | None = None, signed: bool = True):
        params = dict(params or {})
        headers = {"X-MBX-APIKEY": self.s.binance_key}
        if signed:
            params["timestamp"] = int(time.time() * 1000)
            params["recvWindow"] = 10000
            q = urlencode(params)
            q += "&signature=" + sign(self.s.binance_secret, q)
        else:
            q = urlencode(params)
        r = self.http.request(method, f"{self.base}{path}?{q}", headers=headers)
        if r.status_code >= 400:
            # error body from Binance contains code+msg only (no credentials)
            raise BinanceError(f"{method} {path} HTTP {r.status_code}: {r.text[:200]}")
        return r.json()

    def symbols(self) -> set[str]:
        info = self._req("GET", "/fapi/v1/exchangeInfo", signed=False)
        for s in info["symbols"]:
            f = {x["filterType"]: x for x in s["filters"]}
            self._filters[s["symbol"]] = {
                "step": float(f["LOT_SIZE"]["stepSize"]), "min_qty": float(f["LOT_SIZE"]["minQty"]),
                "tick": float(f["PRICE_FILTER"]["tickSize"]),
            }
        return {s["symbol"] for s in info["symbols"] if s.get("status") == "TRADING"}

    def _flt(self, symbol: str) -> dict:
        if symbol not in self._filters:
            self.symbols()
        if symbol not in self._filters:
            raise BinanceError(f"{symbol} not listed on the testnet")
        return self._filters[symbol]

    def _algo(self, symbol: str, side: str, typ: str, trigger: float) -> dict:
        """Conditional (stop/take-profit) order via the Algo Order API (legacy endpoint rejects these with -4120)."""
        return self._req("POST", "/fapi/v1/algoOrder", {
            "algoType": "CONDITIONAL", "symbol": symbol, "side": side, "type": typ,
            "triggerPrice": trigger, "closePosition": "true", "workingType": "MARK_PRICE",
        })

    def cancel_all(self, symbol: str) -> None:
        self._req("DELETE", "/fapi/v1/allOpenOrders", {"symbol": symbol})
        self._req("DELETE", "/fapi/v1/algoOpenOrders", {"symbol": symbol})

    # --- Broker API ---
    def equity(self) -> float:
        for b in self._req("GET", "/fapi/v2/balance"):
            if b["asset"] == "USDT":
                return float(b["balance"])
        raise BinanceError("no USDT balance")

    def open(self, symbol, side, size, entry, sl, tp, trade_id) -> OpenPosition:
        f = self._flt(symbol)
        qty = round_step(size, f["step"])
        if qty < f["min_qty"]:
            raise BinanceError(f"{symbol} size {qty} below min {f['min_qty']}")
        buy, close_side = ("BUY", "SELL") if side == "long" else ("SELL", "BUY")
        order = self._req("POST", "/fapi/v1/order", {
            "symbol": symbol, "side": buy, "type": "MARKET", "quantity": qty,
            "newClientOrderId": trade_id[:36], "newOrderRespType": "RESULT",
        })
        fill = float(order.get("avgPrice") or entry)
        for typ, px in (("STOP_MARKET", sl), ("TAKE_PROFIT_MARKET", tp)):
            self._algo(symbol, close_side, typ, round_step(px, f["tick"]))
        return OpenPosition(trade_id, symbol, side, qty, fill, sl, tp, datetime.now(timezone.utc))

    def book(self, symbol: str) -> tuple[float, float]:
        """Best (bid, ask), used to log the spread at execution."""
        d = self._req("GET", "/fapi/v1/ticker/bookTicker", {"symbol": symbol}, signed=False)
        return float(d["bidPrice"]), float(d["askPrice"])

    def price(self, symbol: str) -> float:
        return float(self._req("GET", "/fapi/v1/ticker/price", {"symbol": symbol}, signed=False)["price"])

    def open_orders(self, symbol: str) -> list[dict]:
        regular = self._req("GET", "/fapi/v1/openOrders", {"symbol": symbol})
        algo = self._req("GET", "/fapi/v1/openAlgoOrders", {"symbol": symbol})
        if isinstance(algo, dict):  # some responses wrap the list
            algo = algo.get("orders", [])
        return list(regular) + list(algo)

    def flatten(self, symbol: str) -> None:
        """Cancel all orders and close any open position at market (used by test-order / kill switch)."""
        self.cancel_all(symbol)
        for x in self._req("GET", "/fapi/v2/positionRisk", {"symbol": symbol}):
            amt = float(x["positionAmt"])
            if amt:
                self._req("POST", "/fapi/v1/order", {
                    "symbol": symbol, "side": "SELL" if amt > 0 else "BUY", "type": "MARKET",
                    "quantity": abs(amt), "reduceOnly": "true"})

    def poll_closed(self, positions: list[OpenPosition]) -> list[ClosedFill]:
        out: list[ClosedFill] = []
        for p in positions:
            risk = self._req("GET", "/fapi/v2/positionRisk", {"symbol": p.symbol})
            if any(abs(float(x["positionAmt"])) > 0 for x in risk):
                continue
            since = int(p.opened_at.timestamp() * 1000)
            trades = self._req("GET", "/fapi/v1/userTrades", {"symbol": p.symbol, "startTime": since})
            close_side = "SELL" if p.side == "long" else "BUY"
            closing = [t for t in trades if t["side"] == close_side]
            if not closing:
                continue
            qty = sum(float(t["qty"]) for t in closing)
            px = sum(float(t["price"]) * float(t["qty"]) for t in closing) / qty
            fees = sum(float(t["commission"]) for t in trades)
            tol = 0.15 * abs(p.tp - p.sl)
            reason = "tp" if abs(px - p.tp) <= tol else "sl" if abs(px - p.sl) <= tol else "manual"
            ts = datetime.fromtimestamp(max(t["time"] for t in closing) / 1000, tz=timezone.utc)
            try:  # remove the leftover protective order
                self.cancel_all(p.symbol)
            except BinanceError as exc:
                log.warning("cleanup open orders failed for %s: %s", p.symbol, exc)
            out.append(ClosedFill(p.trade_id, px, reason, ts, fees))
        return out
