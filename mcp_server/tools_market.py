"""
MCP tools: market data (OHLCV, tick, spread).

Tool names match the LocalAI agent configs exactly:
  get_ohlcv, get_tick, get_spread
"""
from __future__ import annotations

import json
from typing import Any

from mt5_core.connector import MT5Connector, MT5ConnectorError
from mt5_core.data_cache import DataCache


def get_ohlcv(
    symbol: str,
    timeframe: str,
    bars: int = 50,
    *,
    cache: DataCache,
) -> str:
    """Return the most recent `bars` OHLCV candles as a JSON list.

    Each element: {t, o, h, l, c, v} where t is an ISO timestamp string.
    Returns {"error": "mt5_disconnected"} if the cache has no data yet.
    """
    candles = cache.get_candles(str(symbol).upper(), str(timeframe).upper(), n_bars=int(bars))
    if not candles:
        return json.dumps({"error": "no_data", "symbol": symbol, "timeframe": timeframe})

    result = [
        {
            "t": str(c.get("timestamp", "")),
            "o": float(c.get("open", 0.0) or 0.0),
            "h": float(c.get("high", 0.0) or 0.0),
            "l": float(c.get("low", 0.0) or 0.0),
            "c": float(c.get("close", 0.0) or 0.0),
            "v": float(c.get("volume", 0.0) or 0.0),
        }
        for c in candles
    ]
    return json.dumps(result)


def get_tick(symbol: str, *, connector: MT5Connector) -> str:
    """Return current bid, ask, spread_pips, time for a symbol.

    Returns {"error": "mt5_disconnected"} if MT5 is not connected.
    """
    try:
        tick = connector.fetch_tick(str(symbol).upper())
        return json.dumps(tick)
    except MT5ConnectorError:
        return json.dumps({"error": "mt5_disconnected"})
    except Exception as exc:
        return json.dumps({"error": str(exc)})


def get_spread(symbol: str, *, connector: MT5Connector) -> str:
    """Return current spread in pips for a symbol.

    Returns {"error": "mt5_disconnected"} if MT5 is not connected.
    """
    try:
        tick = connector.fetch_tick(str(symbol).upper())
        return json.dumps({
            "symbol": tick.get("symbol"),
            "spread_pips": tick.get("spread_pips"),
            "time": tick.get("time"),
        })
    except MT5ConnectorError:
        return json.dumps({"error": "mt5_disconnected"})
    except Exception as exc:
        return json.dumps({"error": str(exc)})
