"""
MCP tools: SMC analysis (order blocks, FVGs, liquidity levels).

Tool names match the LocalAI agent configs exactly:
  get_order_blocks, get_fvg, get_liquidity_levels
"""
from __future__ import annotations

import json

from mt5_core.data_cache import DataCache
from mt5_core import zone_detector


# Default candle counts for each timeframe context
_OB_BARS = 100   # enough to find structure + OBs
_FVG_BARS = 50
_LIQ_BARS = 100


def get_order_blocks(symbol: str, timeframe: str, *, cache: DataCache) -> str:
    """Return Order Block zones for symbol/timeframe.

    Each zone: {zone_type, price_high, price_low, wick_high, wick_low,
                origin_candle_time, freshness, mitigation_pct, mitigated, structure_break}

    freshness: 1.0 = just formed, 0.0 = oldest candle in window
    mitigation_pct: 0-100, how deeply price has penetrated the zone body
    """
    candles = cache.get_candles(str(symbol).upper(), str(timeframe).upper(), n_bars=_OB_BARS)
    if not candles:
        return json.dumps({"error": "no_data", "symbol": symbol, "timeframe": timeframe})

    try:
        zones = zone_detector.get_order_blocks(candles)
        return json.dumps(zones)
    except Exception as exc:
        return json.dumps({"error": str(exc)})


def get_fvg(symbol: str, timeframe: str, *, cache: DataCache) -> str:
    """Return Fair Value Gap zones for symbol/timeframe.

    Each zone: {zone_type, price_high, price_low, origin_candle_time,
                gap_size, filled_pct, mitigated}

    filled_pct: 0-100, how much of the imbalance has been closed
    """
    candles = cache.get_candles(str(symbol).upper(), str(timeframe).upper(), n_bars=_FVG_BARS)
    if not candles:
        return json.dumps({"error": "no_data", "symbol": symbol, "timeframe": timeframe})

    try:
        zones = zone_detector.get_fvg(candles)
        return json.dumps(zones)
    except Exception as exc:
        return json.dumps({"error": str(exc)})


def get_liquidity_levels(symbol: str, *, cache: DataCache, timeframe: str = "H4") -> str:
    """Return liquidity levels (equal highs/lows, BSL/SSL) for a symbol.

    Uses H4 candles by default for higher-timeframe liquidity context.

    Returns: {buy_side: [...], sell_side: [...]}
    Each zone: {zone_type, price_high, price_low, origin_candle_time, cluster_count}
    """
    candles = cache.get_candles(str(symbol).upper(), str(timeframe).upper(), n_bars=_LIQ_BARS)
    if not candles:
        return json.dumps({"error": "no_data", "symbol": symbol, "timeframe": timeframe})

    try:
        levels = zone_detector.get_liquidity_levels(candles)
        return json.dumps(levels)
    except Exception as exc:
        return json.dumps({"error": str(exc)})
