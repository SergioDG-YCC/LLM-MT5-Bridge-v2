"""
Minimal FastAPI REST layer for the LLM-MT5 Bridge v2 UI.

Exposes four endpoints:

  GET  /status            → system state (desks, risk, MT5 connectivity)
  GET  /positions         → open positions with desk_owner injected
  POST /kill-switch/reset → manual kill-switch reset (body: {"confirm": true})
  GET  /outcome-log       → last 20 rows from outcome_log, newest first

Run alongside the orchestrator loops (same process or separate):
    uvicorn orchestrator.api:app --host 0.0.0.0 --port 8001

Call init_api() before starting uvicorn to inject the MT5 connector:
    from orchestrator.api import init_api
    init_api(connector, db_path)

Desk loop state (running, last_decision, last_symbol) is updated via
update_desk_status() — wire this from the main entry point after the
orchestrator tasks are created.
"""
from __future__ import annotations

import os
import time
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Body
from fastapi.middleware.cors import CORSMiddleware

from orchestrator.risk_supervisor import trading_state
from mt5_core.connector import MT5Connector, MT5ConnectorError
from mt5_core import account_state as acc_module
from orchestrator.desk_isolator import DeskIsolator
from db import db_manager

# ---------------------------------------------------------------------------
# App
# ---------------------------------------------------------------------------

app = FastAPI(title="LLM-MT5 Bridge v2", version="2.0")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["GET", "POST"],
    allow_headers=["*"],
)

# ---------------------------------------------------------------------------
# Module-level state — injected at startup, updated by desk loops
# ---------------------------------------------------------------------------

_connector: MT5Connector | None = None
_db_path: Path = Path("bridge.db")

# Per-desk tracking updated by FastDeskLoop / SmcDeskLoop via update_desk_status()
_desk_state: dict[str, dict[str, Any]] = {
    "fast": {"running": False, "last_decision": None, "last_symbol": None},
    "smc":  {"running": False, "last_decision": None, "last_symbol": None},
}


def _resolve_db_path() -> Path:
    env = os.environ.get("DB_PATH", "").strip()
    return Path(env) if env else Path(__file__).parent.parent / "bridge.db"


def init_api(connector: MT5Connector, db_path: Path | None = None) -> None:
    """
    Inject the MT5 connector and DB path before serving requests.

    Call this from the main entry point after the connector has been
    connected and before uvicorn.run() is called.
    """
    global _connector, _db_path
    _connector = connector
    _db_path = db_path or _resolve_db_path()


def update_desk_status(
    desk: str,
    *,
    running: bool | None = None,
    last_decision: str | None = None,
    last_symbol: str | None = None,
) -> None:
    """
    Update live desk tracking state.

    Called from orchestrator loop run()/stop() and after each agent decision
    to keep /status current.

    Example wiring in FastDeskLoop.run():
        api.update_desk_status("fast", running=True)
    Example after a decision:
        api.update_desk_status("fast", last_decision="enter", last_symbol="EURUSD")
    """
    if desk not in _desk_state:
        return
    if running is not None:
        _desk_state[desk]["running"] = running
    if last_decision is not None:
        _desk_state[desk]["last_decision"] = last_decision
    if last_symbol is not None:
        _desk_state[desk]["last_symbol"] = last_symbol


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _now_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def _fetch_risk_metrics() -> dict[str, Any]:
    """Try to read live drawdown and combined exposure from MT5.

    Returns zeros on MT5ConnectorError or if connector is not initialized.
    Runs synchronously — called from a thread by FastAPI.
    """
    out: dict[str, Any] = {"drawdown_pct": 0.0, "combined_exposure": 0.0, "mt5_connected": False}
    if _connector is None:
        return out
    try:
        state = acc_module.build_live_state(_connector)
        out["drawdown_pct"] = float(state.get("drawdown_pct", 0.0) or 0.0)
        out["mt5_connected"] = True
        isolator = DeskIsolator(_connector, _db_path)
        out["combined_exposure"] = isolator.get_combined_exposure()
    except MT5ConnectorError:
        pass
    except Exception:
        pass
    return out


def _get_positions_with_owner() -> list[dict[str, Any]]:
    """Fetch live positions and inject desk_owner from DB.

    Normalizes field names to match what the UI expects.
    Runs synchronously — called from a thread by FastAPI.
    """
    if _connector is None:
        return []
    try:
        raw_positions = acc_module.get_open_positions(_connector)
    except MT5ConnectorError:
        return []
    except Exception:
        return []

    result = []
    for p in raw_positions:
        ticket = p.get("position_id")
        if ticket is not None:
            desk_owner = db_manager.get_desk_owner_for_ticket(_db_path, int(ticket))
        else:
            desk_owner = "unknown"

        result.append({
            "position_id": ticket,
            "symbol":       p.get("symbol"),
            "direction":    p.get("direction"),     # "buy" | "sell"
            "volume":       p.get("volume"),
            "price_open":   p.get("price_open"),
            "price_current": p.get("price_current"),
            "stop_loss":    p.get("sl"),             # renamed sl → stop_loss for UI compat
            "take_profit":  p.get("tp"),             # renamed tp → take_profit
            "profit":       p.get("profit"),
            "pnl_pct":      p.get("pnl_pct"),
            "desk_owner":   desk_owner,
            "time":         p.get("opened_at"),
        })

    return result


# ---------------------------------------------------------------------------
# Endpoints
# ---------------------------------------------------------------------------

@app.get("/status")
def status() -> dict[str, Any]:
    """
    Return current system state.

    Response shape:
    {
      "fast_desk":  {running, paused, trades_today, last_decision, last_symbol},
      "smc_desk":   {running, paused, trades_today, last_decision, last_symbol},
      "risk":       {kill_switch_active, drawdown_pct, combined_exposure},
      "mt5_connected": bool,
      "updated_at": str
    }
    """
    risk_metrics = _fetch_risk_metrics()

    # trades_today from DB (resets at 00:00 UTC)
    try:
        fast_budget = db_manager.get_desk_budget(_db_path, "fast")
        smc_budget = db_manager.get_desk_budget(_db_path, "smc")
    except Exception:
        fast_budget = {"trades_today": 0}
        smc_budget = {"trades_today": 0}

    return {
        "fast_desk": {
            "running":       _desk_state["fast"]["running"],
            "paused":        trading_state.paused_fast,
            "trades_today":  fast_budget.get("trades_today", 0),
            "last_decision": _desk_state["fast"]["last_decision"],
            "last_symbol":   _desk_state["fast"]["last_symbol"],
        },
        "smc_desk": {
            "running":       _desk_state["smc"]["running"],
            "paused":        trading_state.paused_smc,
            "trades_today":  smc_budget.get("trades_today", 0),
            "last_decision": _desk_state["smc"]["last_decision"],
            "last_symbol":   _desk_state["smc"]["last_symbol"],
        },
        "risk": {
            "kill_switch_active": trading_state.kill_switch_active,
            "drawdown_pct":       risk_metrics["drawdown_pct"],
            "combined_exposure":  risk_metrics["combined_exposure"],
        },
        "mt5_connected": risk_metrics["mt5_connected"],
        "updated_at":    _now_iso(),
    }


@app.get("/positions")
def positions() -> list[dict[str, Any]]:
    """
    Return all open MT5 positions with desk_owner injected from the DB.

    Each item:
    {
      position_id, symbol, direction ("buy"|"sell"), volume,
      price_open, price_current, stop_loss, take_profit,
      profit, pnl_pct, desk_owner ("fast"|"smc"|"unknown"), time
    }
    """
    return _get_positions_with_owner()


@app.post("/kill-switch/reset")
def kill_switch_reset(body: dict[str, Any] = Body(...)) -> dict[str, Any]:
    """
    Reset the kill switch and unpause both desks.

    Requires body: {"confirm": true}
    This requirement prevents accidental resets from browser preflight or
    misconfigured polling.
    """
    if not body.get("confirm"):
        raise HTTPException(
            status_code=400,
            detail="body must contain {\"confirm\": true}",
        )

    if not trading_state.kill_switch_active:
        return {"reset": False, "message": "Kill switch was not active", "updated_at": _now_iso()}

    trading_state.reset_kill_switch()
    return {"reset": True, "message": "Kill switch cleared — both desks unpaused", "updated_at": _now_iso()}


@app.get("/outcome-log")
def outcome_log() -> list[dict[str, Any]]:
    """
    Return the 20 most recent rows from outcome_log, newest first.

    Each item: {id, thesis_id, desk, entry_price, exit_price, pnl_pct,
                was_ai_override, exit_reason, timestamp}
    """
    try:
        return db_manager.get_recent_outcomes(_db_path, n=20)
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc
