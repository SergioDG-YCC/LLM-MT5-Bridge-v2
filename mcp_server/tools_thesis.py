"""
MCP tools: thesis outcome logging.

Tool name: save_thesis_outcome

Upgraded from JSONL stub (item 5) to SQLite via db_manager.save_outcome().
The DB path is resolved from DB_PATH env var (default: ./bridge.db).
"""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from db import db_manager


def _db_path() -> Path:
    env = os.environ.get("DB_PATH", "").strip()
    return Path(env) if env else Path(__file__).parent.parent / "bridge.db"


def save_thesis_outcome(thesis_id: str, result_json: str | dict[str, Any]) -> str:
    """Persist the outcome of a completed thesis to outcome_log.

    Arguments:
        thesis_id:   unique identifier for the thesis
        result_json: JSON string or dict with outcome fields:
                     desk, entry_price, exit_price, pnl_pct,
                     was_ai_override, exit_reason

    Returns:
        {"saved": true, "thesis_id": "...", "backend": "sqlite"}
    """
    if isinstance(result_json, str):
        try:
            result = json.loads(result_json)
        except json.JSONDecodeError:
            result = {"raw": result_json}
    else:
        result = dict(result_json)

    try:
        db_manager.save_outcome(
            _db_path(),
            thesis_id=str(thesis_id or ""),
            desk=str(result.get("desk", "")),
            entry_price=result.get("entry_price"),
            exit_price=result.get("exit_price"),
            pnl_pct=result.get("pnl_pct"),
            was_ai_override=bool(result.get("was_ai_override", False)),
            exit_reason=str(result.get("exit_reason", "")),
        )
        return json.dumps({"saved": True, "thesis_id": thesis_id, "backend": "sqlite"})
    except Exception as exc:
        return json.dumps({"saved": False, "error": str(exc)})
