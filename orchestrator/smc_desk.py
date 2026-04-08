"""
SMC Desk orchestrator loop.

Poll cycle (default 300 s / 5 min):
  1. Skip cycle if trading_state blocks entry (drawdown pause / kill switch)
  2. For each configured symbol:
     a. Query DB for an active thesis on that symbol
     b. Build agent message: include thesis context if one exists, else request fresh analysis
     c. Call LocalAI SMC agent (POST /v1/chat/completions, model=smc-desk-gemma)
     d. Parse <o>...</o> JSON block from response
     e. Route on decision:
        "wait"       → no action (thesis remains active)
        "invalidate" → update thesis status to "invalidated", log reasoning
        "enter"      → validate output, check guards, place order

  Entry gate (checked in order):
    1. trading_state.can_smc_enter()                        — kill switch / drawdown
    2. _validate_smc_output()                               — confidence, sl/tp, lot_size
    3. desk_isolator.can_smc_enter(symbol, direction)       — correlated Fast position

  On "enter":
    - If thesis_id is None in the output → generate uuid4, save new thesis to thesis_cache
    - entry_price = midpoint of entry_zone if both bounds are non-zero, else 0.0 (market)
    - Pass thesis_id to ExecutionOrder so close_position can call save_outcome() on close

Configuration via environment variables:
    LOCALAI_BASE_URL        LocalAI HTTP base (default: http://localhost:8080)
    SMC_DESK_SYMBOLS        Comma-separated symbols (default: EURUSD,GBPUSD)
    SMC_POLL_INTERVAL_S     Poll interval in seconds (default: 300)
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
import uuid
from pathlib import Path
from typing import Any

from mt5_core.connector import MT5Connector
from orchestrator.desk_isolator import DeskIsolator
from orchestrator.execution_engine import ExecutionEngine, ExecutionOrder
from orchestrator.llm_queue import llm_queue
from orchestrator.risk_supervisor import trading_state
from mcp_server import tools_session
from db import db_manager

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------

_SMC_MODEL_NAME = "smc-desk-gemma"
_POLL_INTERVAL_S = float(os.environ.get("SMC_POLL_INTERVAL_S", "300"))
_MIN_CONFIDENCE = 0.6

_DEFAULT_SYMBOLS = ["EURUSD", "GBPUSD"]


def _base_url() -> str:
    return os.environ.get("LOCALAI_BASE_URL", "http://localhost:8080").rstrip("/")


def _symbols() -> list[str]:
    raw = os.environ.get("SMC_DESK_SYMBOLS", "").strip()
    if raw:
        return [s.strip().upper() for s in raw.split(",") if s.strip()]
    return list(_DEFAULT_SYMBOLS)


def _db_path() -> Path:
    env = os.environ.get("DB_PATH", "").strip()
    return Path(env) if env else Path(__file__).parent.parent / "bridge.db"


def _is_dry_run() -> bool:
    return os.environ.get("ACCOUNT_MODE", "dry_run").lower() != "live"


def _now_utc() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


# ---------------------------------------------------------------------------
# Thesis context builder
# ---------------------------------------------------------------------------

def _thesis_summary(thesis: dict[str, Any]) -> str:
    """Build a compact one-line summary of an active thesis for the agent message.

    Keeps the message short intentionally — the agent will call MCP tools if it
    needs fresh price data. This line only tells it what decision was previously
    recorded and at what levels, so it can validate or update rather than restart.
    """
    tid = thesis.get("thesis_id", "?")
    direction = str(thesis.get("direction") or "?").upper()
    bias = str(thesis.get("bias") or "?")
    reasoning = str(thesis.get("reasoning") or "").strip()

    entry_zone = thesis.get("entry_zone") or {}
    ez_low = float(entry_zone.get("price_low", 0.0) or 0.0)
    ez_high = float(entry_zone.get("price_high", 0.0) or 0.0)
    sl = float(thesis.get("sl_price") or 0.0)
    tp = float(thesis.get("tp_price") or 0.0)

    parts = [f"id={tid}", f"bias={bias}", f"dir={direction}"]
    if ez_low and ez_high:
        parts.append(f"entry=[{ez_low:.5f},{ez_high:.5f}]")
    if sl:
        parts.append(f"sl={sl:.5f}")
    if tp:
        parts.append(f"tp={tp:.5f}")
    if reasoning:
        parts.append(f"reason={reasoning!r}")

    return " ".join(parts)


def _build_agent_message(symbol: str, thesis: dict[str, Any] | None) -> str:
    """Construct the user message sent to the SMC agent."""
    now = _now_utc()
    if thesis:
        summary = _thesis_summary(thesis)
        return (
            f"Current time: {now}. "
            f"Active thesis {thesis['thesis_id']} on {symbol}: {summary}. "
            f"Validate or update."
        )
    return (
        f"Current time: {now}. "
        f"Analyze {symbol} for SMC setup. "
        f"Timeframes: D1 bias, H4 structure, H1 entry."
    )


# ---------------------------------------------------------------------------
# Agent call — routed through the shared LLM queue
# ---------------------------------------------------------------------------

# (message construction lives in _build_agent_message above)


# ---------------------------------------------------------------------------
# Output parsing
# ---------------------------------------------------------------------------

_O_BLOCK_RE = re.compile(r"<o>(.*?)</o>", re.DOTALL)


def _parse_output(content: str) -> dict[str, Any] | None:
    """Extract and parse the last <o>...</o> JSON block.

    Returns None on missing or malformed block (orchestrator treats this as "wait").
    """
    matches = _O_BLOCK_RE.findall(content)
    if not matches:
        logger.debug("[smc_desk] No <o> block in agent response")
        return None

    raw = matches[-1].strip()
    try:
        return json.loads(raw)
    except json.JSONDecodeError as exc:
        logger.warning("[smc_desk] Could not parse <o> block JSON: %s — raw: %s", exc, raw[:200])
        return None


def _validate_smc_output(parsed: dict[str, Any], symbol: str) -> bool:
    """
    Validate a parsed SMC output block before placing an order.

    Rejects if:
    - decision is not "enter"
    - confidence < _MIN_CONFIDENCE
    - direction is not "buy" or "sell"
    - sl_price or tp_price is zero
    - lot_size is zero or negative

    "wait" and "invalidate" are not validation errors — they are valid decisions
    handled before this function is called.
    """
    if parsed.get("decision") != "enter":
        logger.info("[smc_desk] %s agent decision: %s", symbol, parsed.get("decision", "?"))
        return False

    confidence = float(parsed.get("confidence", 0.0) or 0.0)
    if confidence < _MIN_CONFIDENCE:
        logger.info("[smc_desk] %s low confidence %.2f — treating as wait", symbol, confidence)
        return False

    direction = str(parsed.get("direction", "")).lower()
    if direction not in ("buy", "sell"):
        logger.warning("[smc_desk] %s invalid direction %r — skipping", symbol, direction)
        return False

    if not float(parsed.get("sl_price", 0.0) or 0.0):
        logger.warning("[smc_desk] %s sl_price is zero — skipping", symbol)
        return False

    if not float(parsed.get("tp_price", 0.0) or 0.0):
        logger.warning("[smc_desk] %s tp_price is zero — skipping", symbol)
        return False

    if float(parsed.get("lot_size", 0.0) or 0.0) <= 0.0:
        logger.warning("[smc_desk] %s lot_size is 0 — skipping", symbol)
        return False

    return True


# ---------------------------------------------------------------------------
# Decision handlers
# ---------------------------------------------------------------------------

def _handle_wait(symbol: str, parsed: dict[str, Any], thesis: dict[str, Any] | None) -> None:
    reasoning = str(parsed.get("reasoning", ""))
    if thesis:
        logger.info("[smc_desk] %s wait — thesis %s remains active. %s",
                    symbol, thesis["thesis_id"], reasoning)
    else:
        logger.info("[smc_desk] %s wait — no active thesis. %s", symbol, reasoning)


def _handle_invalidate(
    db_path: Path,
    symbol: str,
    parsed: dict[str, Any],
    thesis: dict[str, Any] | None,
) -> None:
    """Mark an active thesis as invalidated and log the agent's reasoning."""
    reasoning = str(parsed.get("reasoning", ""))

    if thesis is None:
        # No thesis to invalidate — agent may have been confused; log and ignore
        logger.info("[smc_desk] %s invalidate with no active thesis — ignoring. %s",
                    symbol, reasoning)
        return

    tid = thesis["thesis_id"]
    db_manager.update_thesis_status(db_path, tid, "invalidated")
    logger.info("[smc_desk] %s thesis %s invalidated. reason: %s", symbol, tid, reasoning)


def _resolve_thesis_id(
    db_path: Path,
    symbol: str,
    parsed: dict[str, Any],
    thesis: dict[str, Any] | None,
) -> str:
    """
    Return the thesis_id to attach to this order.

    If the agent returned a thesis_id that matches the active thesis, use it.
    If the agent returned None or a mismatched id (new setup), generate a uuid4
    and save a new thesis record before placing the order.

    Returns the resolved thesis_id string.
    """
    agent_tid = parsed.get("thesis_id") or None
    direction = str(parsed.get("direction", "")).lower()

    # If agent echoed an existing thesis ID, trust it
    if agent_tid and thesis and agent_tid == thesis.get("thesis_id"):
        return agent_tid

    # New thesis — generate ID and persist
    new_tid = str(uuid.uuid4())
    entry_zone = parsed.get("entry_zone") or {}
    thesis_record: dict[str, Any] = {
        "thesis_id": new_tid,
        "symbol": symbol.upper(),
        "timeframe": "H1",
        "bias": "",                    # agent did not return bias separately in the schema
        "decision": "enter",
        "direction": direction,
        "entry_zone": entry_zone,
        "sl_price": parsed.get("sl_price"),
        "tp_price": parsed.get("tp_price"),
        "confidence": parsed.get("confidence"),
        "reasoning": parsed.get("reasoning", ""),
        "override_flags": parsed.get("override_flags", []),
        "status": "active",
    }
    db_manager.upsert_thesis(db_path, thesis_record)
    logger.info("[smc_desk] %s new thesis saved: %s", symbol, new_tid)
    return new_tid


def _entry_price_from_zone(parsed: dict[str, Any]) -> float:
    """
    Compute entry_price from the agent's entry_zone.

    Uses the midpoint of (price_high + price_low) if both are non-zero.
    Returns 0.0 (market order) if the zone is missing or zero.
    """
    zone = parsed.get("entry_zone") or {}
    high = float(zone.get("price_high", 0.0) or 0.0)
    low = float(zone.get("price_low", 0.0) or 0.0)
    if high > 0.0 and low > 0.0:
        return round((high + low) / 2.0, 5)
    return 0.0   # market order


# ---------------------------------------------------------------------------
# Main loop
# ---------------------------------------------------------------------------

class SmcDeskLoop:
    """
    Async orchestrator loop for the SMC desk.

    Usage:
        loop = SmcDeskLoop(connector, db_path)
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
            "[smc_desk] Starting — symbols=%s interval=%ds dry_run=%s",
            self._symbols, int(self._poll_interval_s), _is_dry_run(),
        )

        while self._running:
            try:
                await self._tick()
            except Exception as exc:
                logger.exception("[smc_desk] Unhandled error in tick: %s", exc)
            await asyncio.sleep(self._poll_interval_s)

    def stop(self) -> None:
        self._running = False
        logger.info("[smc_desk] Stopping")

    # ------------------------------------------------------------------
    # Single tick
    # ------------------------------------------------------------------

    async def _tick(self) -> None:
        # Check risk supervisor state before calling the agent at all
        if not trading_state.can_smc_enter():
            logger.info(
                "[smc_desk] Entry blocked by trading_state (paused=%s kill_switch=%s reason=%r)",
                trading_state.paused_smc,
                trading_state.kill_switch_active,
                trading_state.pause_reason,
            )
            return

        for symbol in self._symbols:
            await self._process_symbol(symbol)

    async def _process_symbol(self, symbol: str) -> None:
        """Run one SMC analysis cycle for a single symbol."""

        # Re-check state (kill switch may have fired between symbols)
        if not trading_state.can_smc_enter():
            return

        loop = asyncio.get_event_loop()

        # Gate 1: market session check — skip if the broker reports market closed
        session_json = await loop.run_in_executor(
            None,
            lambda: tools_session.get_market_session(symbol, connector=self._connector),
        )
        session = json.loads(session_json)
        if not session.get("is_open"):
            logger.info(
                "[smc_desk] %s market closed (broker_tz_offset=%ds) — skipping tick",
                symbol, session.get("broker_tz_offset", 0),
            )
            return

        # 1. Load active thesis (if any) from DB — done in executor (sync I/O)
        thesis: dict[str, Any] | None = await loop.run_in_executor(
            None, db_manager.get_active_thesis, self._db_path, symbol
        )

        # 2. Build agent message
        message = _build_agent_message(symbol, thesis)

        # 3. Route through the shared LLM queue (serialises all LocalAI calls)
        # SMC agent makes 3–4 MCP tool calls across D1/H4/H1 — allow longer timeout
        content = await llm_queue.submit(_SMC_MODEL_NAME, message, timeout_s=180)

        # 4. Parse output block
        parsed = _parse_output(content)
        if parsed is None:
            return  # Malformed / missing → treat as wait

        decision = str(parsed.get("decision", "wait")).lower()

        # 5. Route on decision
        if decision == "wait":
            _handle_wait(symbol, parsed, thesis)
            return

        if decision == "invalidate":
            await loop.run_in_executor(
                None, _handle_invalidate, self._db_path, symbol, parsed, thesis
            )
            return

        if decision != "enter":
            logger.warning("[smc_desk] %s unknown decision %r — treating as wait", symbol, decision)
            return

        # --- decision == "enter" ---

        # 6. Validate output fields
        if not _validate_smc_output(parsed, symbol):
            return

        direction = str(parsed["direction"]).lower()
        sl_price = float(parsed["sl_price"])
        tp_price = float(parsed["tp_price"])
        lot_size = float(parsed["lot_size"])
        reasoning = str(parsed.get("reasoning", ""))

        # 7. Isolator guard
        can_enter = await loop.run_in_executor(
            None, self._isolator.can_smc_enter, symbol, direction
        )
        if not can_enter:
            logger.info(
                "[smc_desk] %s %s blocked by isolator (correlated Fast position or disconnected)",
                symbol, direction,
            )
            return

        # 8. Resolve / create thesis_id and persist thesis record
        thesis_id = await loop.run_in_executor(
            None, _resolve_thesis_id, self._db_path, symbol, parsed, thesis
        )

        # 9. Compute entry price from zone midpoint (or 0.0 for market)
        entry_price = _entry_price_from_zone(parsed)

        logger.info(
            "[smc_desk] ENTER %s %s entry=%.5f sl=%.5f tp=%.5f lots=%.2f thesis=%s — %s",
            symbol, direction.upper(), entry_price, sl_price, tp_price,
            lot_size, thesis_id, reasoning,
        )

        # 10. Place order (or dry-run log)
        if _is_dry_run():
            logger.info(
                "[smc_desk] DRY RUN — would place %s %s entry=%.5f lots=%.2f sl=%.5f tp=%.5f thesis=%s",
                symbol, direction, entry_price, lot_size, sl_price, tp_price, thesis_id,
            )
            return

        order = ExecutionOrder(
            symbol=symbol,
            direction=direction,
            entry_price=entry_price,
            sl_price=sl_price,
            tp_price=tp_price,
            lot_size=lot_size,
            desk_owner="smc",
            thesis_id=thesis_id,
        )
        result = self._engine.place_order(order)

        if result.get("status") == "ok":
            logger.info(
                "[smc_desk] Order filled: ticket=%s %s %s lots=%.2f thesis=%s",
                result.get("ticket"), symbol, direction, lot_size, thesis_id,
            )
        else:
            logger.error(
                "[smc_desk] Order failed: %s %s thesis=%s — %s",
                symbol, direction, thesis_id, result.get("error"),
            )
