"""
In-RAM OHLCV cache with background polling loop.

Migrated from heuristic-metatrader5-bridge/src/.../core/runtime/market_state.py.
Adapted: active polling loop (DataCache owns refresh), stripped enrichment/analytics,
exposed get_ohlcv() -> pd.DataFrame interface for MCP tools.
"""
from __future__ import annotations

import asyncio
import logging
from collections import deque
from typing import Any

import pandas as pd

from mt5_core.connector import MT5Connector, MT5ConnectorError

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Merge helpers (preserved from old market_state.py)
# ---------------------------------------------------------------------------

def _merge_candles(
    existing: list[dict[str, Any]],
    incoming: list[dict[str, Any]],
    max_bars: int,
) -> list[dict[str, Any]]:
    """Merge two candle lists, deduplicating by timestamp, keeping most recent max_bars."""
    merged: dict[str, dict[str, Any]] = {}
    for candle in existing + incoming:
        ts = str(candle.get("timestamp", "")).strip()
        if ts:
            merged[ts] = candle
    return [merged[k] for k in sorted(merged.keys())][-max_bars:]


def _candles_to_df(candles: list[dict[str, Any]]) -> pd.DataFrame:
    if not candles:
        return pd.DataFrame(columns=["timestamp", "open", "high", "low", "close", "volume"])
    df = pd.DataFrame(candles)
    if "timestamp" in df.columns:
        df["timestamp"] = pd.to_datetime(df["timestamp"], utc=True, errors="coerce")
        df = df.sort_values("timestamp").reset_index(drop=True)
    for col in ("open", "high", "low", "close", "volume"):
        if col in df.columns:
            df[col] = pd.to_numeric(df[col], errors="coerce")
    return df


# ---------------------------------------------------------------------------
# DataCache
# ---------------------------------------------------------------------------

class DataCache:
    """In-RAM OHLCV cache for all watched (symbol, timeframe) pairs.

    Usage:
        cache = DataCache(connector, [("EURUSD", "M5"), ("EURUSD", "H1")], refresh_interval_s=60)
        asyncio.create_task(cache.start_refresh_loop())
        df = cache.get_ohlcv("EURUSD", "M5", n_bars=50)
    """

    def __init__(
        self,
        connector: MT5Connector,
        pairs: list[tuple[str, str]],
        max_bars: int = 300,
        refresh_interval_s: float = 60.0,
    ) -> None:
        self._connector = connector
        self._pairs = [(str(s).upper(), str(tf).upper()) for s, tf in pairs]
        self._max_bars = max_bars
        self._refresh_interval_s = float(refresh_interval_s)
        # key: "SYMBOL::TIMEFRAME" → deque of candle dicts
        self._store: dict[str, deque[dict[str, Any]]] = {}
        self._running = False

    # ------------------------------------------------------------------
    # Background refresh loop
    # ------------------------------------------------------------------

    async def start_refresh_loop(self) -> None:
        """Run continuously, refreshing all pairs every refresh_interval_s seconds.

        Call this as an asyncio task: asyncio.create_task(cache.start_refresh_loop())
        """
        self._running = True
        logger.info("DataCache refresh loop starting for %d pairs", len(self._pairs))
        while self._running:
            for symbol, timeframe in self._pairs:
                await self._refresh_pair(symbol, timeframe)
            await asyncio.sleep(self._refresh_interval_s)

    async def _refresh_pair(self, symbol: str, timeframe: str) -> None:
        loop = asyncio.get_event_loop()
        try:
            snapshot = await loop.run_in_executor(
                None,
                lambda: self._connector.fetch_snapshot(symbol, timeframe, self._max_bars),
            )
        except MT5ConnectorError as exc:
            logger.warning("DataCache refresh failed for %s/%s: %s", symbol, timeframe, exc)
            return
        except Exception as exc:
            logger.error("Unexpected error refreshing %s/%s: %s", symbol, timeframe, exc)
            return

        incoming = snapshot.get("ohlc") or []
        key = f"{symbol}::{timeframe}"
        existing = list(self._store.get(key, deque(maxlen=self._max_bars)))
        merged = _merge_candles(existing, incoming, self._max_bars)
        self._store[key] = deque(merged, maxlen=self._max_bars)

    def stop(self) -> None:
        self._running = False

    # ------------------------------------------------------------------
    # Public read interface
    # ------------------------------------------------------------------

    def get_ohlcv(self, symbol: str, timeframe: str, n_bars: int = 50) -> pd.DataFrame:
        """Return the most recent n_bars candles as a DataFrame.

        Columns: timestamp (tz-aware datetime), open, high, low, close, volume.
        Returns an empty DataFrame if the pair has not been loaded yet.
        """
        candles = self.get_candles(symbol, timeframe, n_bars)
        return _candles_to_df(candles)

    def get_candles(self, symbol: str, timeframe: str, n_bars: int | None = None) -> list[dict[str, Any]]:
        """Return raw candle dicts (for zone detector and other internal callers)."""
        key = f"{str(symbol).upper()}::{str(timeframe).upper()}"
        store = self._store.get(key)
        if not store:
            return []
        candles = list(store)
        if n_bars is not None and n_bars > 0:
            candles = candles[-n_bars:]
        return candles

    def is_ready(self, symbol: str, timeframe: str, min_bars: int = 20) -> bool:
        """Return True if we have at least min_bars candles cached."""
        return len(self.get_candles(symbol, timeframe)) >= min_bars

    def status(self) -> list[dict[str, Any]]:
        """Summary of all cached pairs (for debugging/health checks)."""
        rows = []
        for key, store in self._store.items():
            symbol, timeframe = key.split("::", 1)
            rows.append({
                "symbol": symbol,
                "timeframe": timeframe,
                "bars_cached": len(store),
                "ready": len(store) >= 20,
            })
        return sorted(rows, key=lambda r: (r["symbol"], r["timeframe"]))
