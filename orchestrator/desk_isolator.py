"""
Desk Isolator — prevents Fast/SMC position interference.

Fix for the Fast→SMC interference bug from the old system:
Fast desk positions' open P&L/exposure was corrupting SMC desk's risk
calculation because both desks shared a single position view. This class
enforces strict per-desk accounting.

Design:
  - Position data comes from mt5_core/account_state.get_open_positions()
    (live MT5 view), then desk ownership is resolved by crossing each
    position_id against db_manager.get_desk_owner_for_ticket() (DB truth).
  - DeskIsolator does NOT call MT5 directly.
  - No new DB queries beyond the existing CRUD functions in db_manager.py.

Exposure metric:
  get_*_exposure() returns gross volume in lots (sum of |volume| for all
  open positions owned by that desk). This is the most accurate metric
  available without fetching per-symbol contract specs. The risk_supervisor
  compares this against per-desk lot limits, not margin_pct, since margin
  per position requires spec data the isolator does not load.
"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from mt5_core.connector import MT5Connector, MT5ConnectorError
from mt5_core import account_state as acc_module
from db import db_manager


def _db_path_default() -> Path:
    env = os.environ.get("DB_PATH", "").strip()
    return Path(env) if env else Path(__file__).parent.parent / "bridge.db"


class DeskIsolator:
    """
    Tracks which positions belong to which desk.

    Prevents a Fast desk position from contaminating SMC desk's
    risk/exposure calculations, and vice-versa.

    Usage:
        isolator = DeskIsolator(connector, db_path)

        # Before SMC places a trade:
        if not isolator.can_smc_enter("EURUSD", "buy"):
            return  # Fast desk already long EURUSD — correlated over-exposure

        # Get per-desk exposure for risk reporting:
        fast_lots = isolator.get_fast_exposure()
        smc_lots  = isolator.get_smc_exposure()
    """

    def __init__(
        self,
        connector: MT5Connector,
        db_path: Path | None = None,
    ) -> None:
        self._connector = connector
        self._db_path = db_path or _db_path_default()

    # ------------------------------------------------------------------
    # Internal: build enriched position list
    # ------------------------------------------------------------------

    def _positions_with_ownership(self) -> list[dict[str, Any]]:
        """Fetch live positions from MT5 and resolve desk ownership from DB.

        account_state.get_open_positions() always returns desk_owner="unknown".
        We override it here by crossing each position_id with the DB.
        Returns an empty list (not an exception) if MT5 is disconnected.
        """
        try:
            positions = acc_module.get_open_positions(self._connector)
        except MT5ConnectorError:
            return []

        for pos in positions:
            ticket = pos.get("position_id")
            if ticket is not None:
                pos["desk_owner"] = db_manager.get_desk_owner_for_ticket(
                    self._db_path, int(ticket)
                )
        return positions

    # ------------------------------------------------------------------
    # Entry guards
    # ------------------------------------------------------------------

    def can_smc_enter(self, symbol: str, proposed_direction: str) -> bool:
        """Return False if Fast desk has an open position on the same symbol
        in the same direction as the proposed SMC entry.

        Rationale: same-direction positions on the same symbol create
        correlated over-exposure — if the trade goes wrong both desks lose
        simultaneously, with no hedge. The opposite direction is explicitly
        allowed (hedging is valid and intentional).

        MT5 disconnection → always False (block). We cannot verify the
        position state, so entering is unsafe. An empty position list from
        a connected terminal means no correlated positions → True (allow).

        Args:
            symbol:             e.g. "EURUSD"
            proposed_direction: "buy" or "sell"

        Returns:
            True  → SMC may proceed with this entry
            False → blocked; correlated Fast position exists, or MT5 disconnected
        """
        if not self._connector.is_connected:
            return False

        symbol_upper = str(symbol or "").strip().upper()
        direction = str(proposed_direction or "").strip().lower()

        for pos in self._positions_with_ownership():
            if (
                pos.get("desk_owner") == "fast"
                and str(pos.get("symbol", "")).upper() == symbol_upper
                and str(pos.get("direction", "")).lower() == direction
            ):
                return False
        return True

    def can_fast_enter(self, symbol: str, proposed_direction: str) -> bool:
        """Return False if SMC desk has an open position on the same symbol
        in the same direction as the proposed Fast entry.

        Mirror of can_smc_enter(). MT5 disconnection → always False (block).

        Args:
            symbol:             e.g. "EURUSD"
            proposed_direction: "buy" or "sell"

        Returns:
            True  → Fast may proceed
            False → blocked; correlated SMC position exists, or MT5 disconnected
        """
        if not self._connector.is_connected:
            return False

        symbol_upper = str(symbol or "").strip().upper()
        direction = str(proposed_direction or "").strip().lower()

        for pos in self._positions_with_ownership():
            if (
                pos.get("desk_owner") == "smc"
                and str(pos.get("symbol", "")).upper() == symbol_upper
                and str(pos.get("direction", "")).lower() == direction
            ):
                return False
        return True

    # ------------------------------------------------------------------
    # Exposure queries
    # ------------------------------------------------------------------

    def get_smc_exposure(self) -> float:
        """Return gross exposure (total lots) for SMC-owned open positions.

        Sums |volume| across all SMC positions. Used by risk_supervisor
        to enforce per-desk lot limits without requiring symbol spec data.
        """
        return self._gross_exposure_for_desk("smc")

    def get_fast_exposure(self) -> float:
        """Return gross exposure (total lots) for Fast-owned open positions."""
        return self._gross_exposure_for_desk("fast")

    def get_combined_exposure(self) -> float:
        """Return total gross exposure (lots) across all known-owned positions.

        Used by the kill switch in risk_supervisor. Positions with
        desk_owner="unknown" (manually opened in terminal) are included
        to prevent blind spots.
        """
        positions = self._positions_with_ownership()
        return round(
            sum(abs(float(pos.get("volume", 0.0) or 0.0)) for pos in positions),
            4,
        )

    def _gross_exposure_for_desk(self, desk: str) -> float:
        positions = self._positions_with_ownership()
        return round(
            sum(
                abs(float(pos.get("volume", 0.0) or 0.0))
                for pos in positions
                if pos.get("desk_owner") == desk
            ),
            4,
        )

    # ------------------------------------------------------------------
    # Convenience: per-desk position lists (for orchestrator loops)
    # ------------------------------------------------------------------

    def get_smc_positions(self) -> list[dict[str, Any]]:
        """Return all live positions owned by SMC desk (with resolved desk_owner)."""
        return [p for p in self._positions_with_ownership() if p.get("desk_owner") == "smc"]

    def get_fast_positions(self) -> list[dict[str, Any]]:
        """Return all live positions owned by Fast desk."""
        return [p for p in self._positions_with_ownership() if p.get("desk_owner") == "fast"]
