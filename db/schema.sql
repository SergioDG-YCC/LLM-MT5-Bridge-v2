-- LLM-MT5-Bridge v2 — SQLite schema
-- Migrated tables: smc_zones, thesis_cache
-- New tables: position_ownership, outcome_log, risk_budget_state
--
-- Run via db_manager.py::ensure_db()
-- WAL mode and synchronous=NORMAL set at connection time.

PRAGMA journal_mode=WAL;
PRAGMA synchronous=NORMAL;

-- ---------------------------------------------------------------------------
-- SMC zones cache
-- Migrated from heuristic-metatrader5-bridge/runtime_db.py::smc_zones
-- Simplified: removed broker_server/account_login partition (single-account
-- architecture in v2), added freshness + mitigation_pct from new zone_detector.
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS smc_zones (
    zone_id             TEXT PRIMARY KEY,
    symbol              TEXT NOT NULL,
    timeframe           TEXT NOT NULL,
    zone_type           TEXT NOT NULL,         -- ob_bullish|ob_bearish|fvg_bullish|fvg_bearish|liquidity_bsl|liquidity_ssl
    price_high          REAL NOT NULL,
    price_low           REAL NOT NULL,
    origin_candle_time  TEXT,
    freshness           REAL NOT NULL DEFAULT 0.0,   -- 0.0-1.0, 1.0=just formed
    mitigation_pct      REAL NOT NULL DEFAULT 0.0,   -- 0-100, how much of zone body was penetrated
    mitigated           INTEGER NOT NULL DEFAULT 0,   -- boolean
    status              TEXT NOT NULL DEFAULT 'active',  -- active|invalidated
    detected_at         TEXT NOT NULL,
    invalidated_at      TEXT,
    updated_at          TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_smc_zones_symbol
    ON smc_zones (symbol, timeframe, status);

CREATE INDEX IF NOT EXISTS idx_smc_zones_freshness
    ON smc_zones (freshness DESC, updated_at);


-- ---------------------------------------------------------------------------
-- SMC thesis cache
-- Stores analyst theses (active + historical, LRU 256 kept in RAM).
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS thesis_cache (
    thesis_id           TEXT PRIMARY KEY,
    symbol              TEXT NOT NULL,
    timeframe           TEXT NOT NULL,
    bias                TEXT NOT NULL,          -- bullish|bearish|neutral
    decision            TEXT,                   -- enter|wait|invalidate
    direction           TEXT,                   -- buy|sell|null
    entry_zone_json     TEXT,                   -- {price_high, price_low}
    sl_price            REAL,
    tp_price            REAL,
    confidence          REAL,
    reasoning           TEXT,
    override_flags_json TEXT NOT NULL DEFAULT '[]',
    status              TEXT NOT NULL DEFAULT 'active',  -- active|closed|invalidated
    created_at          TEXT NOT NULL,
    updated_at          TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_thesis_cache_symbol
    ON thesis_cache (symbol, status, created_at DESC);


-- ---------------------------------------------------------------------------
-- Position ownership
-- NEW — tracks which desk (fast|smc) owns each MT5 position ticket.
-- Written immediately on order fill by execution_engine.py.
-- Read by DeskIsolator and tools_account.py (desk_owner field).
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS position_ownership (
    mt5_ticket          INTEGER PRIMARY KEY,
    symbol              TEXT NOT NULL,
    direction           TEXT NOT NULL,    -- buy|sell
    desk_owner          TEXT NOT NULL,    -- fast|smc
    volume              REAL NOT NULL,
    price_open          REAL NOT NULL,
    sl_price            REAL,
    tp_price            REAL,
    status              TEXT NOT NULL DEFAULT 'open',  -- open|closed
    opened_at           TEXT NOT NULL,
    closed_at           TEXT,
    updated_at          TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_position_ownership_desk
    ON position_ownership (desk_owner, status);

CREATE INDEX IF NOT EXISTS idx_position_ownership_symbol
    ON position_ownership (symbol, status, direction);


-- ---------------------------------------------------------------------------
-- Outcome log
-- NEW — records the result of every closed thesis for memory curator.
-- Written by save_thesis_outcome MCP tool (upgraded from JSONL stub).
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS outcome_log (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    thesis_id           TEXT NOT NULL,
    desk                TEXT NOT NULL,        -- fast|smc
    entry_price         REAL,
    exit_price          REAL,
    pnl_pct             REAL,
    was_ai_override     INTEGER NOT NULL DEFAULT 0,   -- boolean
    exit_reason         TEXT,                 -- tp_hit|sl_hit|manual|invalidated
    timestamp           TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_outcome_log_thesis_id
    ON outcome_log (thesis_id);

CREATE INDEX IF NOT EXISTS idx_outcome_log_desk_timestamp
    ON outcome_log (desk, timestamp DESC);


-- ---------------------------------------------------------------------------
-- Risk budget state
-- NEW — per-desk risk limits + today's trade count.
-- Defaults seeded by db_manager.py::ensure_desk_budget_defaults().
-- Read by tools_account.py::get_desk_budget().
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS risk_budget_state (
    desk                TEXT PRIMARY KEY,     -- fast|smc
    max_risk_pct        REAL NOT NULL,        -- per-trade risk as % of balance
    max_trades_today    INTEGER NOT NULL,     -- max trades allowed per day
    trades_today        INTEGER NOT NULL DEFAULT 0,
    current_exposure_pct REAL NOT NULL DEFAULT 0.0,
    last_reset_date     TEXT NOT NULL,        -- ISO date, reset daily
    updated_at          TEXT NOT NULL
);
