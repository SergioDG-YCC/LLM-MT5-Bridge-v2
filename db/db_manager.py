"""
SQLite database manager for LLM-MT5-Bridge v2.

Migrated from heuristic-metatrader5-bridge/src/.../infra/storage/runtime_db.py.
Simplified: single-account architecture, no broker_server/account_login partition.
New tables: position_ownership, outcome_log, risk_budget_state.
"""
from __future__ import annotations

import json
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator


_SQLITE_TIMEOUT_S = 30.0
_SCHEMA_FILE = Path(__file__).parent / "schema.sql"

_DEFAULT_BUDGETS: dict[str, dict[str, Any]] = {
    "fast": {"max_risk_pct": 1.0, "max_trades_today": 3},
    "smc":  {"max_risk_pct": 2.0, "max_trades_today": 2},
}


# ---------------------------------------------------------------------------
# Connection helpers
# ---------------------------------------------------------------------------

@contextmanager
def db_connection(db_path: Path) -> Iterator[sqlite3.Connection]:
    conn = sqlite3.connect(str(db_path), timeout=_SQLITE_TIMEOUT_S)
    conn.row_factory = sqlite3.Row
    conn.execute(f"PRAGMA busy_timeout={int(_SQLITE_TIMEOUT_S * 1000)}")
    conn.execute("PRAGMA synchronous=NORMAL")
    conn.execute("PRAGMA journal_mode=WAL")
    try:
        yield conn
    finally:
        conn.close()


def _now_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def _today_iso() -> str:
    return time.strftime("%Y-%m-%d", time.gmtime())


# ---------------------------------------------------------------------------
# Schema initialization
# ---------------------------------------------------------------------------

def ensure_db(db_path: Path) -> None:
    """Create all tables (idempotent). Seeds risk budget defaults."""
    db_path.parent.mkdir(parents=True, exist_ok=True)
    schema = _SCHEMA_FILE.read_text(encoding="utf-8")
    with db_connection(db_path) as conn:
        conn.executescript(schema)
        conn.commit()
    ensure_desk_budget_defaults(db_path)


def ensure_desk_budget_defaults(db_path: Path) -> None:
    """Seed risk_budget_state with default values if rows don't exist."""
    today = _today_iso()
    now = _now_iso()
    with db_connection(db_path) as conn:
        for desk, defaults in _DEFAULT_BUDGETS.items():
            conn.execute(
                """
                INSERT OR IGNORE INTO risk_budget_state
                    (desk, max_risk_pct, max_trades_today, trades_today,
                     current_exposure_pct, last_reset_date, updated_at)
                VALUES (?, ?, ?, 0, 0.0, ?, ?)
                """,
                (desk, defaults["max_risk_pct"], defaults["max_trades_today"], today, now),
            )
        conn.commit()


# ---------------------------------------------------------------------------
# Position ownership
# ---------------------------------------------------------------------------

def register_position_ownership(
    db_path: Path,
    *,
    mt5_ticket: int,
    symbol: str,
    direction: str,
    desk_owner: str,
    volume: float,
    price_open: float,
    sl_price: float | None = None,
    tp_price: float | None = None,
    opened_at: str | None = None,
) -> None:
    """Write a new position to the ownership table. Called by execution_engine on fill."""
    now = _now_iso()
    with db_connection(db_path) as conn:
        conn.execute(
            """
            INSERT OR REPLACE INTO position_ownership
                (mt5_ticket, symbol, direction, desk_owner, volume, price_open,
                 sl_price, tp_price, status, opened_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'open', ?, ?)
            """,
            (
                int(mt5_ticket),
                str(symbol).upper(),
                str(direction),
                str(desk_owner),
                float(volume),
                float(price_open),
                float(sl_price) if sl_price else None,
                float(tp_price) if tp_price else None,
                opened_at or now,
                now,
            ),
        )
        conn.commit()


def close_position_ownership(db_path: Path, *, mt5_ticket: int) -> None:
    """Mark a position as closed."""
    now = _now_iso()
    with db_connection(db_path) as conn:
        conn.execute(
            "UPDATE position_ownership SET status='closed', closed_at=?, updated_at=? WHERE mt5_ticket=?",
            (now, now, int(mt5_ticket)),
        )
        conn.commit()


def get_open_positions_by_desk(db_path: Path, desk: str) -> list[dict[str, Any]]:
    """Return all open positions owned by the given desk."""
    with db_connection(db_path) as conn:
        rows = conn.execute(
            "SELECT * FROM position_ownership WHERE desk_owner=? AND status='open'",
            (str(desk),),
        ).fetchall()
    return [dict(row) for row in rows]


def get_desk_owner_for_ticket(db_path: Path, mt5_ticket: int) -> str:
    """Return the desk that owns a ticket, or 'unknown' if not found."""
    with db_connection(db_path) as conn:
        row = conn.execute(
            "SELECT desk_owner FROM position_ownership WHERE mt5_ticket=?",
            (int(mt5_ticket),),
        ).fetchone()
    return row["desk_owner"] if row else "unknown"


def get_all_open_positions(db_path: Path) -> list[dict[str, Any]]:
    """Return all open positions across all desks."""
    with db_connection(db_path) as conn:
        rows = conn.execute(
            "SELECT * FROM position_ownership WHERE status='open'",
        ).fetchall()
    return [dict(row) for row in rows]


# ---------------------------------------------------------------------------
# Outcome log
# ---------------------------------------------------------------------------

def save_outcome(
    db_path: Path,
    *,
    thesis_id: str,
    desk: str,
    entry_price: float | None = None,
    exit_price: float | None = None,
    pnl_pct: float | None = None,
    was_ai_override: bool = False,
    exit_reason: str = "",
) -> None:
    """Write a thesis outcome record to outcome_log."""
    with db_connection(db_path) as conn:
        conn.execute(
            """
            INSERT INTO outcome_log
                (thesis_id, desk, entry_price, exit_price, pnl_pct,
                 was_ai_override, exit_reason, timestamp)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                str(thesis_id),
                str(desk),
                float(entry_price) if entry_price is not None else None,
                float(exit_price) if exit_price is not None else None,
                float(pnl_pct) if pnl_pct is not None else None,
                1 if was_ai_override else 0,
                str(exit_reason),
                _now_iso(),
            ),
        )
        conn.commit()


def get_recent_outcomes(db_path: Path, n: int = 3) -> list[dict[str, Any]]:
    """Return the n most recent rows from outcome_log, newest first.

    Used by risk_supervisor to detect consecutive losses.
    Each row: {thesis_id, desk, pnl_pct, exit_reason, timestamp, ...}
    """
    with db_connection(db_path) as conn:
        rows = conn.execute(
            "SELECT * FROM outcome_log ORDER BY id DESC LIMIT ?",
            (int(n),),
        ).fetchall()
    return [dict(row) for row in rows]


# ---------------------------------------------------------------------------
# Risk budget state
# ---------------------------------------------------------------------------

def get_desk_budget(db_path: Path, desk: str) -> dict[str, Any]:
    """Return risk budget row for the given desk. Resets trades_today if day changed."""
    _reset_daily_counters_if_needed(db_path)
    with db_connection(db_path) as conn:
        row = conn.execute(
            "SELECT * FROM risk_budget_state WHERE desk=?",
            (str(desk),),
        ).fetchone()
    if row is None:
        defaults = _DEFAULT_BUDGETS.get(desk, {"max_risk_pct": 1.0, "max_trades_today": 3})
        return {
            "desk": desk,
            "max_risk_pct": defaults["max_risk_pct"],
            "max_trades_today": defaults["max_trades_today"],
            "trades_today": 0,
            "current_exposure_pct": 0.0,
        }
    return dict(row)


def increment_trades_today(db_path: Path, desk: str) -> None:
    """Increment the trades_today counter for a desk after a successful order."""
    now = _now_iso()
    with db_connection(db_path) as conn:
        conn.execute(
            "UPDATE risk_budget_state SET trades_today=trades_today+1, updated_at=? WHERE desk=?",
            (now, str(desk)),
        )
        conn.commit()


def update_desk_exposure(db_path: Path, desk: str, exposure_pct: float) -> None:
    """Update current_exposure_pct for a desk."""
    now = _now_iso()
    with db_connection(db_path) as conn:
        conn.execute(
            "UPDATE risk_budget_state SET current_exposure_pct=?, updated_at=? WHERE desk=?",
            (float(exposure_pct), now, str(desk)),
        )
        conn.commit()


def _reset_daily_counters_if_needed(db_path: Path) -> None:
    """Reset trades_today to 0 for any desk whose last_reset_date is not today."""
    today = _today_iso()
    now = _now_iso()
    with db_connection(db_path) as conn:
        conn.execute(
            """
            UPDATE risk_budget_state
            SET trades_today=0, last_reset_date=?, updated_at=?
            WHERE last_reset_date != ?
            """,
            (today, now, today),
        )
        conn.commit()


# ---------------------------------------------------------------------------
# Thesis cache (SMC desk)
# ---------------------------------------------------------------------------

def upsert_thesis(db_path: Path, thesis: dict[str, Any]) -> None:
    """Insert or update a thesis record."""
    now = _now_iso()
    with db_connection(db_path) as conn:
        conn.execute(
            """
            INSERT OR REPLACE INTO thesis_cache
                (thesis_id, symbol, timeframe, bias, decision, direction,
                 entry_zone_json, sl_price, tp_price, confidence, reasoning,
                 override_flags_json, status, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                str(thesis.get("thesis_id", "")),
                str(thesis.get("symbol", "")),
                str(thesis.get("timeframe", "")),
                str(thesis.get("bias", "")),
                thesis.get("decision"),
                thesis.get("direction"),
                json.dumps(thesis.get("entry_zone")) if thesis.get("entry_zone") else None,
                thesis.get("sl_price"),
                thesis.get("tp_price"),
                thesis.get("confidence"),
                thesis.get("reasoning"),
                json.dumps(thesis.get("override_flags", [])),
                str(thesis.get("status", "active")),
                thesis.get("created_at", now),
                now,
            ),
        )
        conn.commit()


def update_thesis_status(db_path: Path, thesis_id: str, status: str) -> None:
    """Update the status of a thesis record (e.g. 'active' → 'invalidated' or 'closed')."""
    now = _now_iso()
    with db_connection(db_path) as conn:
        conn.execute(
            "UPDATE thesis_cache SET status=?, updated_at=? WHERE thesis_id=?",
            (str(status), now, str(thesis_id)),
        )
        conn.commit()


def get_active_thesis(db_path: Path, symbol: str) -> dict[str, Any] | None:
    """Return the most recent active thesis for a symbol."""
    with db_connection(db_path) as conn:
        row = conn.execute(
            "SELECT * FROM thesis_cache WHERE symbol=? AND status='active' ORDER BY created_at DESC LIMIT 1",
            (str(symbol).upper(),),
        ).fetchone()
    if row is None:
        return None
    result = dict(row)
    if result.get("entry_zone_json"):
        result["entry_zone"] = json.loads(result["entry_zone_json"])
    if result.get("override_flags_json"):
        result["override_flags"] = json.loads(result["override_flags_json"])
    return result
