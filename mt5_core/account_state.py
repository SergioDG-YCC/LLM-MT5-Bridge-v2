"""
Account state snapshot builder.

Thin wrapper around MT5Connector.fetch_account_runtime() that reshapes the
raw data into the flat state dict the MCP tools and risk supervisor need.
"""
from __future__ import annotations

from typing import Any

from mt5_core.connector import MT5Connector, MT5ConnectorError


def build_live_state(connector: MT5Connector) -> dict[str, Any]:
    """Fetch and return a flat account state snapshot.

    Returns:
        {
            balance: float,
            equity: float,
            margin_pct: float,        # margin used as % of equity
            drawdown_pct: float,      # (balance - equity) / balance * 100
            open_trades_n: int,
            currency: str,
            leverage: int,
            account_mode: str,        # "demo" | "real" | "contest"
            broker_server: str,
        }

    Raises MT5ConnectorError if not connected or account fetch fails.
    """
    runtime = connector.fetch_account_runtime()
    acc = runtime["account_state"]

    balance = float(acc.get("balance", 0.0) or 0.0)
    equity = float(acc.get("equity", 0.0) or 0.0)
    margin = float(acc.get("margin", 0.0) or 0.0)
    drawdown_pct = float(acc.get("drawdown_percent", 0.0) or 0.0)

    margin_pct = round((margin / equity) * 100.0, 2) if equity > 0 else 0.0

    return {
        "balance": balance,
        "equity": equity,
        "margin_pct": margin_pct,
        "drawdown_pct": drawdown_pct,
        "open_trades_n": int(acc.get("open_position_count", 0) or 0),
        "currency": str(acc.get("currency", "") or ""),
        "leverage": int(acc.get("leverage", 0) or 0),
        "account_mode": str(acc.get("account_mode", "unknown") or "unknown"),
        "broker_server": str(acc.get("broker_server", "") or ""),
    }


def get_open_positions(connector: MT5Connector) -> list[dict[str, Any]]:
    """Return all open positions as a list of dicts.

    Each position includes symbol, side, volume, price_open, price_current,
    stop_loss, take_profit, profit, and desk_owner (stub: "unknown" until
    position_ownership DB table is wired in item 6).
    """
    runtime = connector.fetch_account_runtime()
    positions = runtime.get("positions", [])

    result = []
    for p in positions:
        entry_price = float(p.get("price_open", 0.0) or 0.0)
        current_price = float(p.get("price_current", 0.0) or 0.0)
        pnl_pct = 0.0
        if entry_price > 0:
            pnl_pct = round((current_price - entry_price) / entry_price * 100.0, 4)
            if p.get("side") == "sell":
                pnl_pct = -pnl_pct

        result.append({
            "position_id": p.get("position_id"),
            "symbol": p.get("symbol"),
            "direction": p.get("side"),
            "volume": p.get("volume"),
            "price_open": entry_price,
            "price_current": current_price,
            "sl": p.get("stop_loss"),
            "tp": p.get("take_profit"),
            "pnl_pct": pnl_pct,
            "profit": p.get("profit"),
            "desk_owner": "unknown",  # wired to DB in item 6
            "opened_at": p.get("opened_at"),
        })

    return result
