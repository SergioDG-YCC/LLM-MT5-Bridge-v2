// Operations Console — positions list with per-position FAST/SMC desk badge.
// desk_owner comes directly from GET /positions (no ownership API lookup needed).
import type { Component } from "solid-js";
import { Show, For, onMount } from "solid-js";
import { operationsStore, initOperationsStore } from "../stores/operationsStore";
import type { PositionRow } from "../types/api";

// ── Desk badge colours (inline to avoid touching global.css) ─────────────────

const FAST_STYLE = {
  background: "rgba(63,185,80,0.12)",
  color: "#3fb950",
  border: "1px solid rgba(63,185,80,0.35)",
} as const;

const SMC_STYLE = {
  background: "rgba(167,139,250,0.12)",
  color: "#a78bfa",
  border: "1px solid rgba(167,139,250,0.35)",
} as const;

const UNKNOWN_STYLE = {
  background: "transparent",
  color: "var(--text-muted)",
  border: "1px solid var(--border-subtle)",
} as const;

function deskBadgeStyle(owner: string | undefined) {
  if (owner === "fast") return FAST_STYLE;
  if (owner === "smc")  return SMC_STYLE;
  return UNKNOWN_STYLE;
}

function deskLabel(owner: string | undefined): string {
  if (owner === "fast") return "FAST";
  if (owner === "smc")  return "SMC";
  return "—";
}

// ── Formatting helpers ────────────────────────────────────────────────────────

function numStr(v: unknown, dp = 5): string {
  const n = Number(v);
  if (isNaN(n) || v == null) return "—";
  return n.toFixed(dp);
}

function isBuy(direction: string | null | undefined): boolean {
  return String(direction ?? "").toLowerCase() === "buy";
}

// ── Component ─────────────────────────────────────────────────────────────────

const Operations: Component = () => {
  onMount(() => {
    initOperationsStore();
  });

  const positions = () => operationsStore.positions as PositionRow[];

  return (
    <>
      <div
        style={{
          flex: "1",
          display: "flex",
          "flex-direction": "column",
          gap: "6px",
          padding: "8px 10px",
          "overflow-y": "auto",
        }}
      >
        {/* Positions panel */}
        <div class="panel" style={{ "flex-shrink": "0" }}>
          <div class="panel-head">
            <div class="panel-title">
              <span class="panel-dot" style={{ background: "var(--green)" }} />
              Open Positions
            </div>
            <div style={{ display: "flex", gap: "6px", "align-items": "center" }}>
              <span class="cap-badge live">Live</span>
              <span style={{ "font-family": "var(--font-mono)", "font-size": "8px", color: "var(--text-muted)" }}>
                GET /positions · 3 s poll
              </span>
            </div>
          </div>

          <div style={{ "overflow-x": "auto" }}>
            <table class="data-table" style={{ "table-layout": "fixed", "min-width": "760px" }}>
              <colgroup>
                <col style={{ width: "100px" }} />{/* Ticket */}
                <col style={{ width: "60px" }} /> {/* Desk */}
                <col style={{ width: "80px" }} /> {/* Symbol */}
                <col style={{ width: "60px" }} /> {/* Side */}
                <col style={{ width: "50px" }} /> {/* Vol */}
                <col style={{ width: "90px" }} /> {/* Entry */}
                <col style={{ width: "90px" }} /> {/* Current */}
                <col style={{ width: "90px" }} /> {/* SL */}
                <col style={{ width: "90px" }} /> {/* TP */}
                <col style={{ width: "70px" }} /> {/* PnL */}
              </colgroup>
              <thead>
                <tr>
                  <th>Ticket</th>
                  <th>Desk</th>
                  <th>Symbol</th>
                  <th>Side</th>
                  <th style={{ "text-align": "right" }}>Vol</th>
                  <th style={{ "text-align": "right" }}>Entry</th>
                  <th style={{ "text-align": "right" }}>Current</th>
                  <th style={{ "text-align": "right" }}>SL</th>
                  <th style={{ "text-align": "right" }}>TP</th>
                  <th style={{ "text-align": "right" }}>PnL</th>
                </tr>
              </thead>
              <tbody>
                <Show
                  when={positions().length > 0}
                  fallback={
                    <tr>
                      <td
                        colspan="10"
                        style={{ "text-align": "center", color: "var(--text-muted)", padding: "14px" }}
                      >
                        No open positions
                      </td>
                    </tr>
                  }
                >
                  <For each={positions()}>
                    {(p) => (
                      <tr>
                        <td>#{String(p.position_id ?? "—")}</td>
                        <td>
                          {/* Desk pill — green for FAST, purple for SMC */}
                          <span
                            style={{
                              display: "inline-block",
                              "font-family": "var(--font-mono)",
                              "font-size": "7px",
                              "font-weight": "600",
                              "text-transform": "uppercase",
                              "letter-spacing": "0.06em",
                              padding: "1px 5px",
                              "border-radius": "2px",
                              "white-space": "nowrap",
                              ...deskBadgeStyle(p.desk_owner),
                            }}
                          >
                            {deskLabel(p.desk_owner)}
                          </span>
                        </td>
                        <td class="td-sym">{String(p.symbol ?? "—")}</td>
                        <td class={isBuy(p.direction) ? "td-buy" : "td-sell"}>
                          {String(p.direction ?? "—").toUpperCase()}
                        </td>
                        <td style={{ "text-align": "right" }}>{numStr(p.volume, 2)}</td>
                        <td style={{ "text-align": "right" }}>{numStr(p.price_open)}</td>
                        <td style={{ "text-align": "right" }}>{numStr(p.price_current)}</td>
                        <td style={{ "text-align": "right", color: "var(--text-muted)" }}>
                          {numStr(p.stop_loss)}
                        </td>
                        <td style={{ "text-align": "right", color: "var(--text-muted)" }}>
                          {numStr(p.take_profit)}
                        </td>
                        <td
                          style={{ "text-align": "right" }}
                          class={Number(p.profit ?? 0) >= 0 ? "td-pos" : "td-neg"}
                        >
                          {Number(p.profit ?? 0) >= 0 ? "+" : ""}
                          {numStr(p.profit, 2)}
                        </td>
                      </tr>
                    )}
                  </For>
                </Show>
              </tbody>
            </table>
          </div>
        </div>

        {/* Fetch error notice */}
        <Show when={operationsStore.error}>
          <div class="no-write-notice">{operationsStore.error}</div>
        </Show>
      </div>

      <div class="footer-bar">
        <span>LLM-MT5 Bridge v2 · Operations Console</span>
        <span>Source: GET /positions (desk_owner resolved from DB)</span>
        <span>Solid.js · v2</span>
      </div>
    </>
  );
};

export default Operations;
