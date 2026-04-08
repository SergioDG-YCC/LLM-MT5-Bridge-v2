"""
Fast Desk orchestrator loop.

Poll cycle (default 30 s):
  1. Skip cycle if trading_state blocks entry (drawdown pause / kill switch)
  2. Enforce 4-hour max hold — close any Fast-owned position older than MAX_HOLD_S
  3. For each configured symbol, send a minimal message to the LocalAI Fast agent
  4. Parse <o>...</o> JSON block from the agent response
  5. Validate: confidence >= 0.6, sl/tp non-zero, lot_size > 0
  6. Check desk_isolator.can_fast_enter(symbol, direction)
  7. Place order via execution_engine

The agent fetches all market data via MCP tools — no chart data is injected into
the message. The message is intentionally minimal: symbol + current UTC timestamp.

Configuration via environment variables:
    LOCALAI_BASE_URL        LocalAI HTTP base (default: http://localhost:8080)
    FAST_DESK_SYMBOLS       Comma-separated symbols (default: EURUSD)
    FAST_POLL_INTERVAL_S    Poll interval in seconds (default: 30)
    DB_PATH                 SQLite path (default: <repo_root>/bridge.db)
    ACCOUNT_MODE            Must be "live" to place real orders; else dry_run
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import time
from pathlib import Path
from typing import Any

from mt5_core.connector import MT5Connector
from orchestrator.desk_isolator import DeskIsolator
from orchestrator.execution_engine import ExecutionEngine, ExecutionOrder
from orchestrator.llm_queue import llm_queue
from orchestrator.risk_supervisor import trading_state
from mcp_server import tools_session

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------

_FAST_MODEL_NAME = "fast-desk-gemma"
_POLL_INTERVAL_S = float(os.environ.get("FAST_POLL_INTERVAL_S", "30"))
_MAX_HOLD_S = 4 * 3600  # 4 hours — enforced by close_position(), not the agent
_MIN_CONFIDENCE = 0.6

_DEFAULT_SYMBOLS = ["EURUSD"]


def _base_url() -> str:
    return os.environ.get("LOCALAI_BASE_URL", "http://localhost:8080").rstrip("/")


def _symbols() -> list[str]:
    raw = os.environ.get("FAST_DESK_SYMBOLS", "").strip()
    if raw:
        return [s.strip().upper() for s in raw.split(",") if s.strip()]
    return _DEFAULT_SYMBOLS


def _db_path() -> Path:
    env = os.environ.get("DB_PATH", "").strip()
    return Path(env) if env else Path(__file__).parent.parent / "bridge.db"


def _is_dry_run() -> bool:
    return os.environ.get("ACCOUNT_MODE", "dry_run").lower() != "live"


# ---------------------------------------------------------------------------
# Agent call — routed through the shared LLM queue
# ---------------------------------------------------------------------------

def _build_fast_message(symbol: str) -> str:
    now_utc = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    return (
        f"Current time: {now_utc}. "
        f"Analyze {symbol} M5 for a scalp entry opportunity."
    )
    except (KeyError, IndexError, TypeError) as exc:
        logger.warning("Unexpected agent response shape: %s — %s", exc, str(data)[:200])
        return ""


# ---------------------------------------------------------------------------
# Response parsing
# ---------------------------------------------------------------------------

_O_BLOCK_RE = re.compile(r"<o>(.*?)</o>", re.DOTALL)


def _parse_output(content: str) -> dict[str, Any] | None:
    """
    Extract and parse the last <o>...</o> JSON block from the agent response.

    Returns None if no valid block is found (orchestrator treats this as "wait").
    """
    matches = _O_BLOCK_RE.findall(content)
    if not matches:
        logger.debug("No <o> block in agent response")
        return None

    raw = matches[-1].strip()
    try:
        return json.loads(raw)
    except json.JSONDecodeError as exc:
        logger.warning("Could not parse <o> block JSON: %s — raw: %s", exc, raw[:200])
        return None


def _validate_fast_output(parsed: dict[str, Any], symbol: str) -> bool:
    """
    Validate a parsed Fast desk output block.

    Rejects if:
    - decision is not "enter" (nothing to do for "wait")
    - confidence < _MIN_CONFIDENCE
    - direction is not "buy" or "sell"
    - sl_price or tp_price is zero
    - lot_size is zero or negative

    Returns True only if the order may be placed.
    """
    if parsed.get("decision") != "enter":
        logger.info("[fast_desk] %s agent decision: %s", symbol, parsed.get("decision", "?"))
        return False

    confidence = float(parsed.get("confidence", 0.0) or 0.0)
    if confidence < _MIN_CONFIDENCE:
        logger.info("[fast_desk] %s low confidence %.2f — skipping", symbol, confidence)
        return False

    direction = str(parsed.get("direction", "")).lower()
    if direction not in ("buy", "sell"):
        logger.warning("[fast_desk] %s invalid direction %r — skipping", symbol, direction)
        return False

    if not float(parsed.get("sl_price", 0.0) or 0.0):
        logger.warning("[fast_desk] %s sl_price is zero — skipping", symbol)
        return False

    if not float(parsed.get("tp_price", 0.0) or 0.0):
        logger.warning("[fast_desk] %s tp_price is zero — skipping", symbol)
        return False

    if float(parsed.get("lot_size", 0.0) or 0.0) <= 0:
        logger.warning("[fast_desk] %s lot_size is 0 — skipping", symbol)
        return False

    return True


# ---------------------------------------------------------------------------
# Max hold enforcement
# ---------------------------------------------------------------------------

def _enforce_max_hold(isolator: DeskIsolator, engine: ExecutionEngine) -> None:
    """
    Close any Fast-owned position that has been open for longer than MAX_HOLD_S.

    Uses MT5 position open time (unix timestamp stored in the 'time' field of
    each position dict from fetch_account_runtime). If 'time' is missing or
    zero, the position is left open (safe default — do not guess).
    """
    now_ts = int(time.time())
    try:
        fast_positions = isolator.get_fast_positions()
    except Exception as exc:
        logger.warning("[fast_desk] Could not read fast positions for max-hold check: %s", exc)
        return

    for pos in fast_positions:
        open_time = int(pos.get("time", 0) or 0)
        if open_time <= 0:
            continue  # no timestamp — leave position alone

        age_s = now_ts - open_time
        if age_s < _MAX_HOLD_S:
            continue

        ticket = pos.get("position_id")
        if ticket is None:
            continue

        symbol = pos.get("symbol", "?")
        age_h = age_s / 3600
        logger.info(
            "[fast_desk] Max hold exceeded: ticket=%s symbol=%s age=%.1fh — closing",
            ticket, symbol, age_h,
        )

        if _is_dry_run():
            logger.info("[fast_desk] DRY RUN — would close ticket %s", ticket)
            continue

        result = engine.close_position(int(ticket), reason="max_hold_4h")
        if result.get("status") == "ok":
            logger.info("[fast_desk] Closed ticket %s (max hold)", ticket)
        else:
            logger.error("[fast_desk] Failed to close ticket %s: %s", ticket, result.get("error"))


# ---------------------------------------------------------------------------
# Main loop
# ---------------------------------------------------------------------------

class FastDeskLoop:
    """
    Async orchestrator loop for the Fast desk.

    Usage:
        loop = FastDeskLoop(connector, db_path)
        asyncio.create_task(loop.run())
    """

    def __init__(
        self,
        connector: MT5Connector,
        db_path: Path | None = None,
        poll_interval_s: float = _POLL_INTERVAL_S,
        symbols: list[str] | None = None,
    ) -> None:
        self._connector = connector
        self._db_path = db_path or _db_path()
        self._poll_interval_s = poll_interval_s
        self._symbols = symbols or _symbols()
        self._isolator = DeskIsolator(connector, self._db_path)
        self._engine = ExecutionEngine(connector, self._db_path)
        self._running = False

    async def run(self) -> None:
        """Main loop. Run as an asyncio task."""
        self._running = True
        logger.info(
            "[fast_desk] Starting — symbols=%s interval=%ds dry_run=%s",
            self._symbols, int(self._poll_interval_s), _is_dry_run(),
        )

        while self._running:
            try:
                await self._tick()
            except Exception as exc:
                logger.exception("[fast_desk] Unhandled error in tick: %s", exc)
            await asyncio.sleep(self._poll_interval_s)

    def stop(self) -> None:
        self._running = False
        logger.info("[fast_desk] Stopping")

    # ------------------------------------------------------------------
    # Single tick
    # ------------------------------------------------------------------

    async def _tick(self) -> None:
        loop = asyncio.get_event_loop()

        # 1. Enforce max hold — close stale positions before evaluating new entries
        await loop.run_in_executor(
            None, _enforce_max_hold, self._isolator, self._engine
        )

        # 2. Check risk supervisor state — skip entries if paused
        if not trading_state.can_fast_enter():
            logger.info(
                "[fast_desk] Entry blocked by trading_state (paused=%s kill_switch=%s reason=%r)",
                trading_state.paused_fast,
                trading_state.kill_switch_active,
                trading_state.pause_reason,
            )
            return

        # 3. Call agent for each symbol
        for symbol in self._symbols:
            await self._process_symbol(symbol)

    async def _process_symbol(self, symbol: str) -> None:
        """Call the Fast agent for one symbol and execute if the decision is 'enter'."""

        # Gate 1: market session check — skip if the broker reports market closed
        loop = asyncio.get_event_loop()
        session_json = await loop.run_in_executor(
            None,
            lambda: tools_session.get_market_session(symbol, connector=self._connector),
        )
        session = json.loads(session_json)
        if not session.get("is_open"):
            logger.info(
                "[fast_desk] %s market closed (broker_tz_offset=%ds) — skipping tick",
                symbol, session.get("broker_tz_offset", 0),
            )
            return

        # Route through the shared LLM queue (serialises all LocalAI calls)
        content = await llm_queue.submit(
            _FAST_MODEL_NAME, _build_fast_message(symbol), timeout_s=120
        )

        # Parse output block
        parsed = _parse_output(content)
        if parsed is None:
            return  # Malformed / missing block → default to wait

        # Validate fields
        if not _validate_fast_output(parsed, symbol):
            return

        direction = str(parsed["direction"]).lower()
        sl_price = float(parsed["sl_price"])
        tp_price = float(parsed["tp_price"])
        lot_size = float(parsed["lot_size"])
        reasoning = str(parsed.get("reasoning", ""))

        # 4. Desk isolator guard — block if SMC has same symbol+direction open
        can_enter = await asyncio.get_event_loop().run_in_executor(
            None, self._isolator.can_fast_enter, symbol, direction
        )
        if not can_enter:
            logger.info(
                "[fast_desk] %s %s blocked by isolator (correlated SMC position or disconnected)",
                symbol, direction,
            )
            return

        logger.info(
            "[fast_desk] ENTER %s %s sl=%.5f tp=%.5f lots=%.2f — %s",
            symbol, direction.upper(), sl_price, tp_price, lot_size, reasoning,
        )

        # 5. Place order (or dry-run log)
        if _is_dry_run():
            logger.info(
                "[fast_desk] DRY RUN — would place %s %s lots=%.2f sl=%.5f tp=%.5f",
                symbol, direction, lot_size, sl_price, tp_price,
            )
            return

        order = ExecutionOrder(
            symbol=symbol,
            direction=direction,
            entry_price=0.0,         # market order — no limit
            sl_price=sl_price,
            tp_price=tp_price,
            lot_size=lot_size,
            desk_owner="fast",
            thesis_id=None,           # Fast desk does not use thesis IDs
        )
        result = self._engine.place_order(order)

        if result.get("status") == "ok":
            logger.info(
                "[fast_desk] Order filled: ticket=%s %s %s lots=%.2f",
                result.get("ticket"), symbol, direction, lot_size,
            )
        else:
            logger.error(
                "[fast_desk] Order failed: %s %s — %s",
                symbol, direction, result.get("error"),
            )
