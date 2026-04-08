"""
Execution engine — order placement and position closure via MT5.

Accepts ExecutionOrder dataclasses from orchestrator loops.
Never derives trade parameters from heuristic state — all values
(lot_size, sl_price, tp_price, entry_price) are provided by the caller.

On success, immediately tags the position in the DB:
  - db_manager.register_position_ownership()  → desk_owner tagging
  - db_manager.increment_trades_today()        → risk budget counter

On failure, logs and returns {ticket: None, status: "failed", error: str}.
Never raises an exception to the caller.
"""
from __future__ import annotations

import logging
import os
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from mt5_core.connector import MT5Connector, MT5ConnectorError
from db import db_manager

logger = logging.getLogger(__name__)


def _db_path() -> Path:
    env = os.environ.get("DB_PATH", "").strip()
    return Path(env) if env else Path(__file__).parent.parent / "bridge.db"


def _now_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


# ---------------------------------------------------------------------------
# ExecutionOrder dataclass
# ---------------------------------------------------------------------------

@dataclass
class ExecutionOrder:
    """Fully-specified order request passed to place_order().

    All numeric parameters must be pre-computed by the caller (orchestrator
    loop). The execution engine does not derive or validate trade logic.

    Fields:
        symbol:       Broker symbol string (e.g. "EURUSD")
        direction:    "buy" | "sell"
        entry_price:  0.0 = market order; non-zero = limit/stop pending
        sl_price:     Stop loss price (must be non-zero)
        tp_price:     Take profit price (0.0 = no TP)
        lot_size:     Pre-computed lot size from risk_pct × account balance
        desk_owner:   "fast" | "smc"
        thesis_id:    Thesis identifier for SMC desk; None for Fast desk
    """
    symbol: str
    direction: str
    entry_price: float
    sl_price: float
    tp_price: float
    lot_size: float
    desk_owner: str
    thesis_id: str | None = field(default=None)


# ---------------------------------------------------------------------------
# ExecutionEngine
# ---------------------------------------------------------------------------

class ExecutionEngine:
    """Sends orders and closes positions via MT5Connector.

    Usage:
        engine = ExecutionEngine(connector, db_path)
        result = engine.place_order(order)
        result = engine.close_position(ticket, reason="tp_hit")
    """

    def __init__(
        self,
        connector: MT5Connector,
        db_path: Path | None = None,
    ) -> None:
        self._connector = connector
        self._db_path = db_path or _db_path()

    # ------------------------------------------------------------------
    # Order placement
    # ------------------------------------------------------------------

    def place_order(self, order: ExecutionOrder) -> dict[str, Any]:
        """Place a market or pending order from an ExecutionOrder.

        Returns:
            On success: {ticket, status: "filled"|"placed", desk_owner,
                         price, volume, retcode}
            On failure: {ticket: None, status: "failed", error: str}

        Side effects on success:
            - Writes position to position_ownership table (desk tagging)
            - Increments trades_today counter for the desk
        """
        if not self._connector.is_connected:
            return self._failed("mt5_disconnected")

        entry_type = "market" if float(order.entry_price or 0.0) == 0.0 else "limit"

        instruction = {
            "symbol": str(order.symbol).upper(),
            "side": str(order.direction).lower(),
            "entry_type": entry_type,
            "volume": float(order.lot_size),
            "entry_price": float(order.entry_price),
            "stop_loss": float(order.sl_price),
            "take_profit": float(order.tp_price) if order.tp_price else 0.0,
            "comment": f"desk:{order.desk_owner}" + (f"|tid:{order.thesis_id[:40]}" if order.thesis_id else ""),
            "execution_constraints": {"max_slippage_points": 20},
        }

        try:
            result = self._connector.send_execution_instruction(instruction)
        except MT5ConnectorError as exc:
            logger.error("place_order MT5 error [%s %s]: %s", order.direction, order.symbol, exc)
            return self._failed(str(exc))
        except Exception as exc:
            logger.exception("place_order unexpected error [%s %s]", order.direction, order.symbol)
            return self._failed(str(exc))

        if not result.get("ok"):
            err = f"retcode={result.get('retcode')} comment={result.get('comment')}"
            logger.warning("place_order rejected [%s %s]: %s", order.direction, order.symbol, err)
            return self._failed(err)

        ticket = int(result.get("position") or result.get("order") or 0)
        fill_price = float(result.get("price", order.entry_price) or order.entry_price)
        status = "filled" if entry_type == "market" else "placed"

        # Tag the position in the DB immediately
        if ticket > 0:
            try:
                db_manager.register_position_ownership(
                    self._db_path,
                    mt5_ticket=ticket,
                    symbol=str(order.symbol).upper(),
                    direction=str(order.direction).lower(),
                    desk_owner=str(order.desk_owner),
                    volume=float(order.lot_size),
                    price_open=fill_price,
                    sl_price=float(order.sl_price) if order.sl_price else None,
                    tp_price=float(order.tp_price) if order.tp_price else None,
                    opened_at=_now_iso(),
                )
                db_manager.increment_trades_today(self._db_path, str(order.desk_owner))
            except Exception as exc:
                # DB write failure does not roll back the order — log and continue
                logger.error("DB tagging failed for ticket %d: %s", ticket, exc)

        logger.info(
            "place_order OK ticket=%d desk=%s %s %s @ %.5f lot=%.2f",
            ticket, order.desk_owner, order.direction, order.symbol, fill_price, order.lot_size,
        )
        return {
            "ticket": ticket,
            "status": status,
            "desk_owner": order.desk_owner,
            "price": fill_price,
            "volume": float(result.get("volume", order.lot_size)),
            "retcode": result.get("retcode"),
            "error": None,
        }

    # ------------------------------------------------------------------
    # Position closure
    # ------------------------------------------------------------------

    def close_position(self, ticket: int, reason: str = "") -> dict[str, Any]:
        """Close an open position by ticket.

        Looks up symbol, direction, and volume from the position_ownership DB.
        If the position is not in the DB (e.g. manually opened), falls back
        to scanning MT5 positions directly.

        On success, if a thesis_id is associated, calls db_manager.save_outcome()
        with exit data for the outcome_log.

        Returns:
            On success: {ticket, status: "closed", exit_price, reason}
            On failure: {ticket, status: "failed", error: str}
        """
        if not self._connector.is_connected:
            return self._failed("mt5_disconnected", ticket=ticket)

        # Resolve position details from DB first
        owned = self._resolve_owned_position(ticket)
        if owned is None:
            return self._failed(f"position {ticket} not found in ownership DB or MT5", ticket=ticket)

        symbol = str(owned.get("symbol", ""))
        direction = str(owned.get("direction", ""))
        volume = float(owned.get("volume", 0.0) or 0.0)
        desk_owner = str(owned.get("desk_owner", "unknown"))
        thesis_id = owned.get("thesis_id")  # None for fast desk
        price_open = float(owned.get("price_open", 0.0) or 0.0)

        if not symbol or not direction or volume <= 0:
            return self._failed(f"incomplete position data for ticket {ticket}: {owned}", ticket=ticket)

        try:
            result = self._connector.close_position(
                symbol=symbol,
                position_id=int(ticket),
                side=direction,
                volume=volume,
            )
        except MT5ConnectorError as exc:
            logger.error("close_position MT5 error ticket=%d: %s", ticket, exc)
            return self._failed(str(exc), ticket=ticket)
        except Exception as exc:
            logger.exception("close_position unexpected error ticket=%d", ticket)
            return self._failed(str(exc), ticket=ticket)

        if not result.get("ok"):
            err = f"retcode={result.get('retcode')} comment={result.get('comment')}"
            logger.warning("close_position rejected ticket=%d: %s", ticket, err)
            return self._failed(err, ticket=ticket)

        exit_price = float(result.get("price", 0.0) or 0.0)

        # Mark closed in ownership DB
        try:
            db_manager.close_position_ownership(self._db_path, mt5_ticket=int(ticket))
        except Exception as exc:
            logger.error("DB close_ownership failed for ticket %d: %s", ticket, exc)

        # Record outcome if thesis_id is available
        if thesis_id:
            pnl_pct = 0.0
            if price_open > 0 and exit_price > 0:
                raw = (exit_price - price_open) / price_open * 100.0
                pnl_pct = round(raw if direction == "buy" else -raw, 4)
            try:
                db_manager.save_outcome(
                    self._db_path,
                    thesis_id=str(thesis_id),
                    desk=desk_owner,
                    entry_price=price_open,
                    exit_price=exit_price,
                    pnl_pct=pnl_pct,
                    was_ai_override=False,
                    exit_reason=str(reason),
                )
            except Exception as exc:
                logger.error("save_outcome failed for thesis %s: %s", thesis_id, exc)

        logger.info(
            "close_position OK ticket=%d desk=%s @ %.5f reason=%s",
            ticket, desk_owner, exit_price, reason,
        )
        return {
            "ticket": ticket,
            "status": "closed",
            "exit_price": exit_price,
            "reason": reason,
            "error": None,
        }

    # ------------------------------------------------------------------
    # SL/TP modification (used by custody engine)
    # ------------------------------------------------------------------

    def modify_sltp(
        self,
        ticket: int,
        *,
        sl_price: float | None = None,
        tp_price: float | None = None,
    ) -> dict[str, Any]:
        """Modify stop loss and/or take profit of an open position.

        Returns {ok, ticket, retcode, error}.
        """
        if not self._connector.is_connected:
            return {"ok": False, "ticket": ticket, "error": "mt5_disconnected"}

        owned = self._resolve_owned_position(ticket)
        if owned is None:
            return {"ok": False, "ticket": ticket, "error": f"position {ticket} not found"}

        symbol = str(owned.get("symbol", ""))
        try:
            result = self._connector.modify_position_levels(
                symbol=symbol,
                position_id=int(ticket),
                stop_loss=sl_price,
                take_profit=tp_price,
            )
            return {
                "ok": result.get("ok", False),
                "ticket": ticket,
                "retcode": result.get("retcode"),
                "error": None if result.get("ok") else result.get("comment"),
            }
        except MT5ConnectorError as exc:
            return {"ok": False, "ticket": ticket, "error": str(exc)}

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _resolve_owned_position(self, ticket: int) -> dict[str, Any] | None:
        """Return position details from ownership DB, or fall back to live MT5."""
        try:
            rows = db_manager.get_all_open_positions(self._db_path)
            for row in rows:
                if int(row.get("mt5_ticket", 0) or 0) == int(ticket):
                    return row
        except Exception as exc:
            logger.warning("DB position lookup failed for ticket %d: %s", ticket, exc)

        # Fallback: scan live MT5 positions
        try:
            runtime = self._connector.fetch_account_runtime()
            for pos in runtime.get("positions", []):
                if int(pos.get("position_id", 0) or 0) == int(ticket):
                    return {
                        "symbol": pos.get("symbol"),
                        "direction": pos.get("side"),
                        "volume": pos.get("volume"),
                        "price_open": pos.get("price_open"),
                        "desk_owner": "unknown",
                        "thesis_id": None,
                    }
        except MT5ConnectorError:
            pass

        return None

    @staticmethod
    def _failed(error: str, ticket: int | None = None) -> dict[str, Any]:
        return {"ticket": ticket, "status": "failed", "error": error}
