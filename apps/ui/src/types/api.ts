// Type definitions for the LLM-MT5 Bridge v2 API (orchestrator/api.py).

// ── /status ──────────────────────────────────────────────────────────────────

export interface DeskStatus {
  running: boolean;
  paused: boolean;
  trades_today: number;
  last_decision: string | null;
  last_symbol: string | null;
}

export interface RiskStatus {
  kill_switch_active: boolean;
  drawdown_pct: number;
  combined_exposure: number;
}

export interface BridgeStatus {
  fast_desk: DeskStatus;
  smc_desk: DeskStatus;
  risk: RiskStatus;
  mt5_connected: boolean;
  updated_at: string;
}

// ── /positions ────────────────────────────────────────────────────────────────

export interface PositionRow {
  position_id: number | null;
  symbol: string | null;
  /** "buy" | "sell" */
  direction: string | null;
  volume: number | null;
  price_open: number | null;
  price_current: number | null;
  stop_loss: number | null;
  take_profit: number | null;
  profit: number | null;
  pnl_pct: number | null;
  /** "fast" | "smc" | "unknown" */
  desk_owner: string;
  /** ISO timestamp or null */
  time: string | null;
}

// ── /outcome-log ──────────────────────────────────────────────────────────────

export interface OutcomeRow {
  id: number;
  thesis_id: string | null;
  desk: string;
  entry_price: number | null;
  exit_price: number | null;
  pnl_pct: number | null;
  was_ai_override: number;  // 0 | 1 from SQLite
  exit_reason: string;
  timestamp: string;
}

// ── Boot state (UI-internal) ──────────────────────────────────────────────────
// State names kept compatible with BootOverlay.tsx which uses Record<BootState,string>.

export type BootState =
  | "launching_ui"
  | "waiting_for_control_plane"    // polling /status — shown by BootOverlay
  | "control_plane_detected_syncing" // first response received — shown by BootOverlay
  | "ready"
  | "reconnecting"
  | "degraded_unavailable";

// ── Stub types for old route components kept in the router ────────────────────
// These satisfy TypeScript imports in unchanged files that will render empty
// state at runtime. Remove when those routes are adapted to the v2 API.

// eslint-disable-next-line @typescript-eslint/no-explicit-any
export type AlertItem = any;
// eslint-disable-next-line @typescript-eslint/no-explicit-any
export type AlertSeverity = any;
// eslint-disable-next-line @typescript-eslint/no-explicit-any
export type CapabilityState = any;
// eslint-disable-next-line @typescript-eslint/no-explicit-any
export type RecentDeal = any;
// eslint-disable-next-line @typescript-eslint/no-explicit-any
export type OrderRow = any;
// eslint-disable-next-line @typescript-eslint/no-explicit-any
export type OwnershipItem = any;
// eslint-disable-next-line @typescript-eslint/no-explicit-any
export type AccountPayload = any;
// eslint-disable-next-line @typescript-eslint/no-explicit-any
export type ExposureState = any;
// eslint-disable-next-line @typescript-eslint/no-explicit-any
export type ChartResponse = any;
// eslint-disable-next-line @typescript-eslint/no-explicit-any
export type SymbolSpec = any;
// eslint-disable-next-line @typescript-eslint/no-explicit-any
export type CatalogResponse = any;
// eslint-disable-next-line @typescript-eslint/no-explicit-any
export type CatalogEntry = any;
// eslint-disable-next-line @typescript-eslint/no-explicit-any
export type LiveStateSnapshot = any;
// eslint-disable-next-line @typescript-eslint/no-explicit-any
export type RiskStatusPayload = any;
// eslint-disable-next-line @typescript-eslint/no-explicit-any
export type RiskLimitsPayload = any;
// eslint-disable-next-line @typescript-eslint/no-explicit-any
export type RiskProfilePayload = any;
// eslint-disable-next-line @typescript-eslint/no-explicit-any
export type OwnershipPayload = any;
// eslint-disable-next-line @typescript-eslint/no-explicit-any
export type FeedRow = any;
// eslint-disable-next-line @typescript-eslint/no-explicit-any
export type SmcThesis = any;
// eslint-disable-next-line @typescript-eslint/no-explicit-any
export type SmcZone = any;
// eslint-disable-next-line @typescript-eslint/no-explicit-any
export type SmcEventRow = any;
// eslint-disable-next-line @typescript-eslint/no-explicit-any
export type Candle = any;
// eslint-disable-next-line @typescript-eslint/no-explicit-any
export type FastActivityResponse = any;
// eslint-disable-next-line @typescript-eslint/no-explicit-any
export type FastSignalRow = any;
// eslint-disable-next-line @typescript-eslint/no-explicit-any
export type FastTradeLogRow = any;
// eslint-disable-next-line @typescript-eslint/no-explicit-any
export type FastZoneRow = any;
// eslint-disable-next-line @typescript-eslint/no-explicit-any
export type PipelineSnapshotResponse = any;
// eslint-disable-next-line @typescript-eslint/no-explicit-any
export type CorrelationMatrixResponse = any;
// eslint-disable-next-line @typescript-eslint/no-explicit-any
export type CorrelationPairRow = any;
