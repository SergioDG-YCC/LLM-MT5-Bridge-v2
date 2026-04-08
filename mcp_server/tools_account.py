"""
MCP tools: account state, open positions, desk budget.

Tool names match the LocalAI agent configs exactly:
  get_account_state, get_open_positions, get_desk_budget

desk_owner on positions is now wired to position_ownership DB table (item 6).
get_desk_budget() now reads from risk_budget_state DB table (item 6).
"""
from __future__ import annotations

import json
import os
from pathlib import Path

from mt5_core.connector import MT5Connector, MT5ConnectorError
from mt5_core import account_state as acc_module
from db import db_manager


def _db_path() -> Path:
    env = os.environ.get("DB_PATH", "").strip()
    return Path(env) if env else Path(__file__).parent.parent / "bridge.db"


def get_account_state(*, connector: MT5Connector) -> str:
    """Return a flat account state snapshot.

    Returns:
        {balance, equity, margin_pct, drawdown_pct, open_trades_n,
         currency, leverage, account_mode, broker_server}
    """
    try:
        state = acc_module.build_live_state(connector)
        return json.dumps(state)
    except MT5ConnectorError:
        return json.dumps({"error": "mt5_disconnected"})
    except Exception as exc:
        return json.dumps({"error": str(exc)})


def get_open_positions(*, connector: MT5Connector) -> str:
    """Return all open positions with desk_owner from position_ownership DB.

    Each position:
        {position_id, symbol, direction, volume, price_open, price_current,
         sl, tp, pnl_pct, profit, desk_owner, opened_at}

    desk_owner is resolved from the position_ownership table.
    Falls back to "unknown" for positions not registered there
    (e.g. manually opened in MT5 terminal).
    """
    try:
        positions = acc_module.get_open_positions(connector)
    except MT5ConnectorError:
        return json.dumps({"error": "mt5_disconnected"})
    except Exception as exc:
        return json.dumps({"error": str(exc)})

    # Enrich each position with desk_owner from DB
    db = _db_path()
    for pos in positions:
        ticket = pos.get("position_id")
        if ticket:
            try:
                pos["desk_owner"] = db_manager.get_desk_owner_for_ticket(db, int(ticket))
            except Exception:
                pass  # desk_owner stays "unknown"

    return json.dumps(positions)


def get_desk_budget(desk: str, *, connector: MT5Connector) -> str:
    """Return the current risk budget for a desk ("fast" or "smc").

    Returns:
        {desk, max_risk_pct, max_trades_today, trades_today,
         current_exposure_pct}

    Reads from risk_budget_state table. Resets trades_today automatically
    if the date has changed since last access.
    """
    desk = str(desk or "").strip().lower()
    try:
        budget = db_manager.get_desk_budget(_db_path(), desk)
        return json.dumps({
            "desk": desk,
            "max_risk_pct": budget.get("max_risk_pct", 1.0),
            "max_trades_today": budget.get("max_trades_today", 3),
            "trades_today": budget.get("trades_today", 0),
            "current_exposure_pct": budget.get("current_exposure_pct", 0.0),
        })
    except Exception as exc:
        return json.dumps({"error": str(exc)})
