"""
Risk supervisor — observes account state and enforces trading limits.

Runs as an async loop (60-second poll). On each tick:
  1. Reads account state (drawdown) via mt5_core/account_state
  2. Reads position exposure via DeskIsolator
  3. Checks consecutive losses from outcome_log (3-loss kill switch)
  4. Updates the module-level TradingState singleton

Rules enforced (from agents/knowledge/risk_rules.md):
  - drawdown_pct >= 5.0 → pause both desks
  - drawdown recovers below 4.5% → auto-unpause (if kill switch is not active)
  - 3 consecutive losses (any desk) → kill switch ON (manual reset required)
  - MT5 disconnection → pause both desks until reconnected

The supervisor does NOT place, modify, or close positions.
It only reads state and updates TradingState.

Orchestrator loops import the singleton:
    from orchestrator.risk_supervisor import trading_state
"""
from __future__ import annotations

import asyncio
import logging
import os
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from mt5_core.connector import MT5Connector, MT5ConnectorError
from mt5_core import account_state as acc_module
from orchestrator.desk_isolator import DeskIsolator
from db import db_manager

logger = logging.getLogger(__name__)

_POLL_INTERVAL_S = 60.0
_DRAWDOWN_PAUSE_THRESHOLD = 5.0    # % — pause both desks
_DRAWDOWN_RESUME_THRESHOLD = 4.5   # % — auto-resume (hysteresis)
_CONSECUTIVE_LOSS_LIMIT = 3        # losses in a row → kill switch


def _db_path() -> Path:
    env = os.environ.get("DB_PATH", "").strip()
    return Path(env) if env else Path(__file__).parent.parent / "bridge.db"


def _log_path() -> Path:
    env = os.environ.get("RISK_LOG_PATH", "").strip()
    return Path(env) if env else Path(__file__).parent.parent / "risk_supervisor.log"


def _write_log(message: str) -> None:
    """Append a timestamped line to risk_supervisor.log."""
    ts = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    line = f"{ts} {message}\n"
    try:
        log = _log_path()
        log.parent.mkdir(parents=True, exist_ok=True)
        with log.open("a", encoding="utf-8") as f:
            f.write(line)
    except Exception as exc:
        logger.warning("risk log write failed: %s", exc)
    logger.info("[risk_supervisor] %s", message)


# ---------------------------------------------------------------------------
# TradingState singleton
# ---------------------------------------------------------------------------

@dataclass
class TradingState:
    """Module-level singleton tracking tradeable state for both desks.

    Modified exclusively by RiskSupervisor._enforce().
    Read by orchestrator loops via trading_state.can_fast_enter() etc.

    Fields:
        paused_fast:        Fast desk is paused (drawdown or kill switch)
        paused_smc:         SMC desk is paused
        kill_switch_active: Latched True after 3 consecutive losses.
                            Requires manual reset via reset_kill_switch().
        pause_reason:       Human-readable last pause reason for logging.
    """
    paused_fast: bool = False
    paused_smc: bool = False
    kill_switch_active: bool = False
    pause_reason: str = ""
    _consecutive_losses: int = field(default=0, repr=False)

    def can_fast_enter(self) -> bool:
        """Return True if Fast desk is allowed to place a new entry."""
        return not self.paused_fast and not self.kill_switch_active

    def can_smc_enter(self) -> bool:
        """Return True if SMC desk is allowed to place a new entry."""
        return not self.paused_smc and not self.kill_switch_active

    def activate_kill_switch(self, reason: str) -> None:
        """Latch the kill switch. Pauses both desks. Manual reset required."""
        if not self.kill_switch_active:
            self.kill_switch_active = True
            self.paused_fast = True
            self.paused_smc = True
            self.pause_reason = reason
            _write_log(f"KILL_SWITCH_ON reason={reason!r}")

    def reset_kill_switch(self) -> None:
        """Manual reset: clear kill switch and unpause both desks.

        Call this only after operator review. Does not clear drawdown pause —
        if drawdown is still >= 5%, the supervisor will re-pause on next tick.
        """
        self.kill_switch_active = False
        self.paused_fast = False
        self.paused_smc = False
        self._consecutive_losses = 0
        self.pause_reason = ""
        _write_log("KILL_SWITCH_RESET manual reset by operator")

    def _pause_both(self, reason: str) -> None:
        changed = not self.paused_fast or not self.paused_smc
        self.paused_fast = True
        self.paused_smc = True
        self.pause_reason = reason
        if changed:
            _write_log(f"BOTH_PAUSED reason={reason!r}")

    def _resume_both(self) -> None:
        if self.paused_fast or self.paused_smc:
            self.paused_fast = False
            self.paused_smc = False
            self.pause_reason = ""
            _write_log("BOTH_RESUMED drawdown recovered below threshold")


# Module-level singleton — imported by orchestrator loops
trading_state = TradingState()


# ---------------------------------------------------------------------------
# RiskSupervisor
# ---------------------------------------------------------------------------

class RiskSupervisor:
    """Async loop that enforces risk rules against the module-level trading_state.

    Usage:
        supervisor = RiskSupervisor(connector, db_path)
        asyncio.create_task(supervisor.run())
    """

    def __init__(
        self,
        connector: MT5Connector,
        db_path: Path | None = None,
        poll_interval_s: float = _POLL_INTERVAL_S,
    ) -> None:
        self._connector = connector
        self._db_path = db_path or _db_path()
        self._poll_interval_s = poll_interval_s
        self._isolator = DeskIsolator(connector, self._db_path)
        self._running = False

    async def run(self) -> None:
        """Main supervisor loop. Run as an asyncio task."""
        self._running = True
        _write_log("SUPERVISOR_START poll_interval=%ds" % int(self._poll_interval_s))
        while self._running:
            try:
                await self._tick()
            except Exception as exc:
                logger.exception("Unhandled error in risk supervisor tick: %s", exc)
            await asyncio.sleep(self._poll_interval_s)

    def stop(self) -> None:
        self._running = False
        _write_log("SUPERVISOR_STOP")

    # ------------------------------------------------------------------
    # Single tick — called every poll_interval_s
    # ------------------------------------------------------------------

    async def _tick(self) -> None:
        loop = asyncio.get_event_loop()

        # 1. Account state
        account = await loop.run_in_executor(None, self._fetch_account)
        if account is None:
            # MT5 disconnected — block all entries
            if trading_state.can_fast_enter() or trading_state.can_smc_enter():
                trading_state._pause_both("mt5_disconnected")
            return

        drawdown_pct = float(account.get("drawdown_pct", 0.0) or 0.0)

        # 2. Position exposure (informational — logged, not acted on here)
        combined = self._isolator.get_combined_exposure()
        fast_lots = self._isolator.get_fast_exposure()
        smc_lots = self._isolator.get_smc_exposure()

        # 3. Enforce drawdown rule
        self._enforce_drawdown(drawdown_pct)

        # 4. Enforce kill switch from consecutive losses
        await loop.run_in_executor(None, self._check_consecutive_losses)

        # Log tick summary
        _write_log(
            f"TICK drawdown={drawdown_pct:.2f}% exposure=({fast_lots:.2f}F+{smc_lots:.2f}S={combined:.2f}L) "
            f"paused_fast={trading_state.paused_fast} paused_smc={trading_state.paused_smc} "
            f"kill_switch={trading_state.kill_switch_active}"
        )

    def _fetch_account(self) -> dict[str, Any] | None:
        """Fetch account state. Returns None on MT5ConnectorError."""
        try:
            return acc_module.build_live_state(self._connector)
        except MT5ConnectorError:
            return None
        except Exception as exc:
            logger.error("Unexpected error fetching account state: %s", exc)
            return None

    def _enforce_drawdown(self, drawdown_pct: float) -> None:
        """Pause or resume desks based on drawdown threshold."""
        if trading_state.kill_switch_active:
            # Kill switch is latched — drawdown rule cannot override or clear it
            return

        if drawdown_pct >= _DRAWDOWN_PAUSE_THRESHOLD:
            trading_state._pause_both(f"drawdown={drawdown_pct:.2f}%")
        elif drawdown_pct < _DRAWDOWN_RESUME_THRESHOLD:
            # Hysteresis: only resume if drawdown is clearly below threshold
            trading_state._resume_both()

    def _check_consecutive_losses(self) -> None:
        """Read the last 3 outcome_log rows and activate kill switch if all are losses."""
        if trading_state.kill_switch_active:
            return  # Already latched — nothing to do

        try:
            recent = db_manager.get_recent_outcomes(self._db_path, n=_CONSECUTIVE_LOSS_LIMIT)
        except Exception as exc:
            logger.warning("Could not read outcome_log: %s", exc)
            return

        if len(recent) < _CONSECUTIVE_LOSS_LIMIT:
            # Not enough history yet — cannot confirm consecutive losses
            trading_state._consecutive_losses = len(
                [r for r in recent if (r.get("pnl_pct") or 0.0) < 0]
            )
            return

        all_losses = all(
            (r.get("pnl_pct") or 0.0) < 0
            for r in recent
        )

        if all_losses:
            trading_state._consecutive_losses = _CONSECUTIVE_LOSS_LIMIT
            trading_state.activate_kill_switch(
                f"3_consecutive_losses desks="
                f"{','.join(str(r.get('desk','?')) for r in recent)}"
            )
        else:
            # Count how many of the most recent are losses (streak from newest)
            streak = 0
            for r in recent:  # newest first (ORDER BY id DESC)
                if (r.get("pnl_pct") or 0.0) < 0:
                    streak += 1
                else:
                    break
            trading_state._consecutive_losses = streak
