"""
LLM-MT5 Bridge v2 — main entry point.

Starts all components in dependency order, then runs all async loops
concurrently until KeyboardInterrupt.

Startup order:
  1. Load .env (if python-dotenv is installed)
  2. MT5Connector.connect()
  3. db_manager.ensure_db()
  4. DataCache — background OHLCV refresh loop
  5. RiskSupervisor — 60-second risk poll loop
  6. FastAPI via uvicorn — port 8001 (non-blocking asyncio task)
  7. FastDeskLoop — 30-second agent poll loop
  8. SmcDeskLoop  — 5-minute agent poll loop
  All loops run concurrently via asyncio.gather().

Shutdown (Ctrl+C):
  Loops are stopped, MT5Connector.shutdown() is called.

Environment: see .env.example for all configurable variables.
"""
from __future__ import annotations

import asyncio
import logging
import os
import sys
from pathlib import Path

# ── Optional .env loading ─────────────────────────────────────────────────────
# Install python-dotenv in your venv for .env support: pip install python-dotenv
try:
    from dotenv import load_dotenv  # type: ignore
    _env_file = Path(__file__).parent / ".env"
    if _env_file.exists():
        load_dotenv(_env_file)
        print(f"[main] Loaded environment from {_env_file}")
except ImportError:
    pass  # python-dotenv not installed — rely on shell environment

# ── Logging ───────────────────────────────────────────────────────────────────
_LOG_LEVEL = os.environ.get("LOG_LEVEL", "INFO").upper()
logging.basicConfig(
    level=getattr(logging, _LOG_LEVEL, logging.INFO),
    format="%(asctime)s %(levelname)-8s %(name)s — %(message)s",
    datefmt="%Y-%m-%dT%H:%M:%SZ",
    stream=sys.stdout,
)
logger = logging.getLogger("main")

# ── Core imports (after env is loaded) ───────────────────────────────────────
from mt5_core.connector import MT5Connector, MT5ConnectorError
from mt5_core.data_cache import DataCache
from db import db_manager
from orchestrator.risk_supervisor import RiskSupervisor
from orchestrator.fast_desk import FastDeskLoop
from orchestrator.smc_desk import SmcDeskLoop
import orchestrator.api as api_module
from orchestrator.api import app as fastapi_app


# ── Configuration helpers ─────────────────────────────────────────────────────

def _parse_list(key: str, default: str) -> list[str]:
    raw = os.environ.get(key, default).strip()
    return [s.strip().upper() for s in raw.split(",") if s.strip()]


def _db_path() -> Path:
    env = os.environ.get("DB_PATH", "").strip()
    return Path(env) if env else Path(__file__).parent / "bridge.db"


def _build_connector() -> MT5Connector:
    return MT5Connector(
        terminal_path=os.environ.get("MT5_TERMINAL_PATH", ""),
        watch_symbols=_parse_list("MT5_WATCH_SYMBOLS", "EURUSD"),
        magic_number=int(os.environ.get("MT5_MAGIC_NUMBER", "20260315")),
        account_mode_guard=os.environ.get("ACCOUNT_MODE", "dry_run").lower(),
    )


def _build_cache(connector: MT5Connector) -> DataCache:
    """Build DataCache covering all symbols and timeframes both desks need."""
    fast_symbols = _parse_list("FAST_DESK_SYMBOLS", "EURUSD")
    smc_symbols  = _parse_list("SMC_DESK_SYMBOLS",  "EURUSD,GBPUSD")
    all_symbols  = list(dict.fromkeys(fast_symbols + smc_symbols))  # deduplicated

    # Fast desk needs M5 + H1; SMC desk needs H1 + H4 + D1
    timeframes = ["M5", "H1", "H4", "D1"]
    pairs = [(sym, tf) for sym in all_symbols for tf in timeframes]

    refresh_s = float(os.environ.get("CACHE_REFRESH_S", "60"))
    return DataCache(connector, pairs, refresh_interval_s=refresh_s)


# ── Main ──────────────────────────────────────────────────────────────────────

async def _main() -> None:
    db_path = _db_path()
    connector = _build_connector()

    # 1. Connect to MT5 terminal
    logger.info("Connecting to MT5 terminal…")
    try:
        connector.connect()
        logger.info("MT5 connected.")
    except MT5ConnectorError as exc:
        logger.critical("MT5 connection failed: %s", exc)
        logger.critical(
            "Ensure MT5 terminal is running and the account is logged in. "
            "Set MT5_TERMINAL_PATH if the terminal is not on the default path."
        )
        sys.exit(1)

    # 2. Ensure database schema
    logger.info("Initialising database at %s…", db_path)
    db_manager.ensure_db(db_path)
    logger.info("Database ready.")

    # 3. Data cache (OHLCV — background refresh; also used by in-process MCP if ever wired)
    cache = _build_cache(connector)

    # 4. Risk supervisor
    supervisor = RiskSupervisor(connector, db_path)

    # 5. Desk loops
    fast_loop = FastDeskLoop(connector, db_path)
    smc_loop  = SmcDeskLoop(connector, db_path)

    # 6. REST API — wire connector into orchestrator.api, then start uvicorn
    api_module.init_api(connector, db_path)
    api_module.update_desk_status("fast", running=True)
    api_module.update_desk_status("smc",  running=True)

    import uvicorn  # noqa: PLC0415 — import after env is loaded
    api_port = int(os.environ.get("API_PORT", "8001"))
    uvicorn_config = uvicorn.Config(
        fastapi_app,
        host="0.0.0.0",
        port=api_port,
        log_level="warning",
    )
    uvicorn_server = uvicorn.Server(uvicorn_config)
    # Disable uvicorn's own signal handlers — asyncio Ctrl+C path handles shutdown
    uvicorn_server.install_signal_handlers = lambda: None  # type: ignore[method-assign]

    logger.info("API server starting on port %d…", api_port)
    logger.info(
        "Dry-run mode: %s (set ACCOUNT_MODE=live to place real orders)",
        os.environ.get("ACCOUNT_MODE", "dry_run"),
    )

    # 7. Run all loops concurrently
    try:
        await asyncio.gather(
            cache.start_refresh_loop(),
            supervisor.run(),
            uvicorn_server.serve(),
            fast_loop.run(),
            smc_loop.run(),
        )
    except asyncio.CancelledError:
        pass  # normal shutdown path
    finally:
        # 8. Graceful shutdown
        logger.info("Shutting down…")
        fast_loop.stop()
        smc_loop.stop()
        supervisor.stop()
        api_module.update_desk_status("fast", running=False)
        api_module.update_desk_status("smc",  running=False)
        connector.shutdown()
        logger.info("MT5 disconnected. Goodbye.")


def main() -> None:
    try:
        asyncio.run(_main())
    except KeyboardInterrupt:
        logger.info("KeyboardInterrupt received — stopping.")


if __name__ == "__main__":
    main()
