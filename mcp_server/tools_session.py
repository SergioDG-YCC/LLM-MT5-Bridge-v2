"""
MCP tool: market session gate.

Tool name matches the LocalAI agent config exactly:
  get_market_session

Wraps MT5Connector.fetch_market_session().  All times are returned in UTC;
the broker_tz_offset field is informational only — callers should not need
to perform timezone arithmetic.
"""
from __future__ import annotations

import json

from mt5_core.connector import MT5Connector, MT5ConnectorError


def get_market_session(symbol: str, *, connector: MT5Connector) -> str:
    """Return current session state for a symbol.

    Response fields
    ---------------
    is_open        bool   — True if a trade session is open right now
    broker_tz_offset int  — broker server seconds ahead of UTC (+7200 = UTC+2)
    open_time      str   — UTC ISO-8601 of current session start ("" if closed)
    close_time     str   — UTC ISO-8601 of current session end  ("" if closed)

    Returns {"error": "mt5_disconnected"} if MT5 is unreachable.
    """
    try:
        result = connector.fetch_market_session(str(symbol).upper())
        return json.dumps(result)
    except MT5ConnectorError:
        return json.dumps({"error": "mt5_disconnected"})
    except Exception as exc:
        return json.dumps({"error": str(exc)})
