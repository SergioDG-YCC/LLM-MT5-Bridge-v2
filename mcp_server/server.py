"""
MCP server entry point — stdio transport.

LocalAI launches this as a subprocess and communicates via stdin/stdout.
The server must start cleanly within 2 seconds.

Usage:
    python -m mcp_server.server

Environment variables (all optional):
    MT5_TERMINAL_PATH   — absolute path to MT5 terminal executable
    MT5_WATCH_SYMBOLS   — comma-separated symbols, e.g. "EURUSD,GBPUSD"
    MT5_WATCH_TIMEFRAMES — comma-separated timeframes, e.g. "M5,H1,H4"
    CACHE_REFRESH_S     — cache poll interval in seconds (default: 60)
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
from typing import Any

import mcp.types as types
from mcp.server import Server
from mcp.server.stdio import stdio_server

from mt5_core.connector import MT5Connector, MT5ConnectorError
from mt5_core.data_cache import DataCache
from mcp_server import tools_market, tools_smc, tools_account, tools_thesis, tools_session

logging.basicConfig(level=logging.WARNING)
logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Bootstrap: connector + cache (module-level singletons)
# ---------------------------------------------------------------------------

def _parse_env_list(key: str, default: str = "") -> list[str]:
    return [s.strip() for s in os.environ.get(key, default).split(",") if s.strip()]


_TERMINAL_PATH = os.environ.get("MT5_TERMINAL_PATH", "")
_WATCH_SYMBOLS = _parse_env_list("MT5_WATCH_SYMBOLS", "EURUSD")
_WATCH_TIMEFRAMES = _parse_env_list("MT5_WATCH_TIMEFRAMES", "M5,H1,H4")
_CACHE_REFRESH_S = float(os.environ.get("CACHE_REFRESH_S", "60"))

connector = MT5Connector(
    terminal_path=_TERMINAL_PATH,
    watch_symbols=_WATCH_SYMBOLS,
)

_pairs = [(sym, tf) for sym in _WATCH_SYMBOLS for tf in _WATCH_TIMEFRAMES]
cache = DataCache(connector, _pairs, refresh_interval_s=_CACHE_REFRESH_S)


# ---------------------------------------------------------------------------
# Tool registry
# ---------------------------------------------------------------------------

_TOOL_SCHEMAS: list[types.Tool] = [
    types.Tool(
        name="get_ohlcv",
        description="Get OHLCV bars for a symbol/timeframe. Returns [{t,o,h,l,c,v}, ...].",
        inputSchema={
            "type": "object",
            "properties": {
                "symbol": {"type": "string", "description": "e.g. EURUSD"},
                "timeframe": {"type": "string", "description": "e.g. M5, H1, H4"},
                "bars": {"type": "integer", "default": 50, "description": "Number of bars to return"},
            },
            "required": ["symbol", "timeframe"],
        },
    ),
    types.Tool(
        name="get_tick",
        description="Get current bid, ask, spread_pips and time for a symbol.",
        inputSchema={
            "type": "object",
            "properties": {
                "symbol": {"type": "string", "description": "e.g. EURUSD"},
            },
            "required": ["symbol"],
        },
    ),
    types.Tool(
        name="get_spread",
        description="Get current spread in pips for a symbol.",
        inputSchema={
            "type": "object",
            "properties": {
                "symbol": {"type": "string", "description": "e.g. EURUSD"},
            },
            "required": ["symbol"],
        },
    ),
    types.Tool(
        name="get_order_blocks",
        description=(
            "Get SMC Order Block zones for a symbol/timeframe. "
            "Each zone includes freshness (0-1) and mitigation_pct (0-100)."
        ),
        inputSchema={
            "type": "object",
            "properties": {
                "symbol": {"type": "string"},
                "timeframe": {"type": "string", "description": "e.g. H1, H4"},
            },
            "required": ["symbol", "timeframe"],
        },
    ),
    types.Tool(
        name="get_fvg",
        description="Get Fair Value Gap zones for a symbol/timeframe. Each zone includes filled_pct.",
        inputSchema={
            "type": "object",
            "properties": {
                "symbol": {"type": "string"},
                "timeframe": {"type": "string"},
            },
            "required": ["symbol", "timeframe"],
        },
    ),
    types.Tool(
        name="get_liquidity_levels",
        description=(
            "Get liquidity levels (equal highs/lows, BSL/SSL) for a symbol. "
            "Returns {buy_side: [...], sell_side: [...]}."
        ),
        inputSchema={
            "type": "object",
            "properties": {
                "symbol": {"type": "string"},
            },
            "required": ["symbol"],
        },
    ),
    types.Tool(
        name="get_account_state",
        description="Get current account snapshot: balance, equity, margin_pct, drawdown_pct, open_trades_n.",
        inputSchema={
            "type": "object",
            "properties": {},
            "required": [],
        },
    ),
    types.Tool(
        name="get_open_positions",
        description="Get all open positions with symbol, direction, sl, tp, pnl_pct, desk_owner.",
        inputSchema={
            "type": "object",
            "properties": {},
            "required": [],
        },
    ),
    types.Tool(
        name="get_desk_budget",
        description="Get the current risk budget for a desk (fast or smc): max_risk_pct, current_exposure_pct, trades_today.",
        inputSchema={
            "type": "object",
            "properties": {
                "desk": {"type": "string", "enum": ["fast", "smc"]},
            },
            "required": ["desk"],
        },
    ),
    types.Tool(
        name="save_thesis_outcome",
        description="Persist the outcome of a completed thesis to the outcome log.",
        inputSchema={
            "type": "object",
            "properties": {
                "thesis_id": {"type": "string"},
                "result_json": {
                    "type": "string",
                    "description": "JSON string with outcome fields: desk, entry_price, exit_price, pnl_pct, was_ai_override, exit_reason",
                },
            },
            "required": ["thesis_id", "result_json"],
        },
    ),
    types.Tool(
        name="get_market_session",
        description=(
            "Check if the trade session is currently open for a symbol. "
            "Returns {is_open, broker_tz_offset, open_time, close_time} with all times in UTC."
        ),
        inputSchema={
            "type": "object",
            "properties": {
                "symbol": {"type": "string", "description": "e.g. EURUSD"},
            },
            "required": ["symbol"],
        },
    ),
]


# ---------------------------------------------------------------------------
# MCP server
# ---------------------------------------------------------------------------

server: Server = Server("mt5-bridge")


@server.list_tools()
async def list_tools() -> list[types.Tool]:
    return _TOOL_SCHEMAS


@server.call_tool()
async def call_tool(name: str, arguments: dict[str, Any]) -> list[types.TextContent]:
    """Route a tool call to the appropriate handler and return JSON text."""

    def _result(json_str: str) -> list[types.TextContent]:
        return [types.TextContent(type="text", text=json_str)]

    def _mt5_error() -> list[types.TextContent]:
        return _result(json.dumps({"error": "mt5_disconnected"}))

    if not connector.is_connected and name not in ("save_thesis_outcome",):
        # Attempt to connect lazily on first tool call
        try:
            connector.connect()
        except MT5ConnectorError:
            return _mt5_error()

    try:
        if name == "get_ohlcv":
            return _result(tools_market.get_ohlcv(
                symbol=arguments["symbol"],
                timeframe=arguments["timeframe"],
                bars=int(arguments.get("bars", 50)),
                cache=cache,
            ))

        elif name == "get_tick":
            return _result(tools_market.get_tick(
                symbol=arguments["symbol"],
                connector=connector,
            ))

        elif name == "get_spread":
            return _result(tools_market.get_spread(
                symbol=arguments["symbol"],
                connector=connector,
            ))

        elif name == "get_order_blocks":
            return _result(tools_smc.get_order_blocks(
                symbol=arguments["symbol"],
                timeframe=arguments["timeframe"],
                cache=cache,
            ))

        elif name == "get_fvg":
            return _result(tools_smc.get_fvg(
                symbol=arguments["symbol"],
                timeframe=arguments["timeframe"],
                cache=cache,
            ))

        elif name == "get_liquidity_levels":
            return _result(tools_smc.get_liquidity_levels(
                symbol=arguments["symbol"],
                cache=cache,
            ))

        elif name == "get_account_state":
            return _result(tools_account.get_account_state(connector=connector))

        elif name == "get_open_positions":
            return _result(tools_account.get_open_positions(connector=connector))

        elif name == "get_desk_budget":
            return _result(tools_account.get_desk_budget(
                desk=arguments["desk"],
                connector=connector,
            ))

        elif name == "save_thesis_outcome":
            return _result(tools_thesis.save_thesis_outcome(
                thesis_id=arguments["thesis_id"],
                result_json=arguments["result_json"],
            ))

        elif name == "get_market_session":
            return _result(tools_session.get_market_session(
                symbol=arguments["symbol"],
                connector=connector,
            ))

        else:
            return _result(json.dumps({"error": f"unknown_tool: {name}"}))

    except MT5ConnectorError:
        return _mt5_error()
    except Exception as exc:
        logger.exception("Unhandled error in tool %s", name)
        return _result(json.dumps({"error": str(exc)}))


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

async def _main() -> None:
    # Connect to MT5 (best-effort — tools will retry lazily)
    try:
        connector.connect()
        logger.info("MT5 connected. Starting cache refresh loop.")
        asyncio.create_task(cache.start_refresh_loop())
    except MT5ConnectorError as exc:
        logger.warning("MT5 not available at startup (%s). Tools will retry on first call.", exc)

    async with stdio_server() as streams:
        await server.run(
            streams[0],
            streams[1],
            server.create_initialization_options(),
        )


if __name__ == "__main__":
    asyncio.run(_main())
