// API client for LLM-MT5 Bridge v2.
// Four endpoints, all proxied through Vite to http://127.0.0.1:8001 (orchestrator/api.py).
import type { BridgeStatus, PositionRow, OutcomeRow } from "../types/api";

async function get<T>(path: string): Promise<T> {
  const res = await fetch(path, {
    cache: "no-store",
    headers: {
      Accept: "application/json",
      "Cache-Control": "no-cache, no-store, max-age=0",
      Pragma: "no-cache",
    },
  });
  if (!res.ok) {
    throw new Error(`HTTP ${res.status} ${res.statusText} — ${path}`);
  }
  return res.json() as Promise<T>;
}

async function post<T>(path: string, body: unknown): Promise<T> {
  const res = await fetch(path, {
    method: "POST",
    headers: { "Content-Type": "application/json", Accept: "application/json" },
    body: JSON.stringify(body),
  });
  if (!res.ok) {
    throw new Error(`HTTP ${res.status} ${res.statusText} — ${path}`);
  }
  return res.json() as Promise<T>;
}

export const api = {
  /** Full system status: desk state, risk metrics, MT5 connectivity. */
  status: () => get<BridgeStatus>("/status"),

  /** Open positions with desk_owner injected from the DB. */
  positions: () => get<PositionRow[]>("/positions"),

  /** Reset the kill switch. Requires { confirm: true } in the body. */
  killSwitchReset: () =>
    post<{ reset: boolean; message: string; updated_at: string }>(
      "/kill-switch/reset",
      { confirm: true }
    ),

  /** Last 20 outcome_log rows, newest first. */
  outcomeLog: () => get<OutcomeRow[]>("/outcome-log"),
};
