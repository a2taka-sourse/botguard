"""Live public OHLCV kline fetchers for Japanese exchanges (GMO Coin & bitbank).
Pure Python standard library — zero external dependencies.
"""

from __future__ import annotations

import datetime as dt
import json
import urllib.request
from dataclasses import dataclass


@dataclass(frozen=True)
class Candle:
    timestamp_ms: int
    open: float
    high: float
    low: float
    close: float
    volume: float


def _http_get_json(url: str, timeout: float = 10.0) -> dict:
    req = urllib.request.Request(url, headers={"User-Agent": "BotGuard-Linter/0.1"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def fetch_gmo_klines(symbol: str = "BTC", interval: str = "1hour", days: int = 10) -> list[Candle]:
    """Fetch multi-day klines from GMO Coin public API."""
    candles: list[Candle] = []
    today = dt.date.today()
    for offset in range(days, 0, -1):
        day = (today - dt.timedelta(days=offset)).strftime("%Y%m%d")
        url = f"https://api.coin.z.com/public/v1/klines?symbol={symbol}&interval={interval}&date={day}"
        try:
            data = _http_get_json(url)
            if data.get("status") != 0:
                continue
            for row in data.get("data", []):
                candles.append(
                    Candle(
                        timestamp_ms=int(row["openTime"]),
                        open=float(row["open"]),
                        high=float(row["high"]),
                        low=float(row["low"]),
                        close=float(row["close"]),
                        volume=float(row["volume"]),
                    )
                )
        except Exception:
            continue
    candles.sort(key=lambda c: c.timestamp_ms)
    return candles


def fetch_bitbank_klines(pair: str = "btc_jpy", interval: str = "1hour", days: int = 10) -> list[Candle]:
    """Fetch multi-day candlesticks from bitbank public API."""
    candles: list[Candle] = []
    today = dt.date.today()
    for offset in range(days, 0, -1):
        day = (today - dt.timedelta(days=offset)).strftime("%Y%m%d")
        url = f"https://public.bitbank.cc/{pair}/candlestick/{interval}/{day}"
        try:
            data = _http_get_json(url)
            if data.get("success") != 1:
                continue
            for block in data.get("data", {}).get("candlestick", []):
                for row in block.get("ohlcv", []):
                    candles.append(
                        Candle(
                            timestamp_ms=int(row[5]),
                            open=float(row[0]),
                            high=float(row[1]),
                            low=float(row[2]),
                            close=float(row[3]),
                            volume=float(row[4]),
                        )
                    )
        except Exception:
            continue
    candles.sort(key=lambda c: c.timestamp_ms)
    return candles
