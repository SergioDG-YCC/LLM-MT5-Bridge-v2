// GlobalStatusStrip — top bar reading from the new /status endpoint shape.
import type { Component } from "solid-js";
import { Show } from "solid-js";
import { runtimeStore } from "../stores/runtimeStore";

function fmt(v: unknown, dp = 2): string {
  const n = Number(v);
  if (isNaN(n) || v == null) return "—";
  return n.toFixed(dp);
}

function connDotClass(reachable: boolean): string {
  return reachable ? "gs-dot gs-dot-up live-pulse" : "gs-dot gs-dot-down";
}

export const GlobalStatusStrip: Component = () => {
  const status = () => runtimeStore.status;
  const risk   = () => status()?.risk;
  const fast   = () => status()?.fast_desk;
  const smc    = () => status()?.smc_desk;

  const lastSec = () => {
    const t = runtimeStore.lastUpdated;
    if (!t) return null;
    return Math.floor((Date.now() - new Date(t).getTime()) / 1000);
  };

  return (
    <div
      style={{
        display: "flex",
        "align-items": "center",
        gap: "5px",
        padding: "6px 14px",
        background: "var(--bg-panel)",
        "border-bottom": "1px solid var(--border-subtle)",
        "flex-shrink": "0",
        "flex-wrap": "wrap",
        "min-height": "var(--strip-height)",
      }}
    >
      {/* MT5 connection */}
      <div class="gs-chip">
        <span class={connDotClass(runtimeStore.reachable)} />
        <span class="gs-k">MT5</span>
        <span
          class="gs-v"
          style={{ color: status()?.mt5_connected ? "var(--green)" : "var(--red)" }}
        >
          {status()?.mt5_connected ? "Connected" : runtimeStore.reachable ? "API up · MT5 off" : "Unreachable"}
        </span>
      </div>

      {/* Kill switch indicator */}
      <Show when={risk()}>
        <div class="gs-chip">
          <span class={`gs-dot ${risk()!.kill_switch_active ? "gs-dot-down" : "gs-dot-up"}`} />
          <span class="gs-k">Kill sw</span>
          <span
            class="gs-v"
            style={{ color: risk()!.kill_switch_active ? "var(--red)" : "var(--green)" }}
          >
            {risk()!.kill_switch_active ? "ACTIVE" : "OK"}
          </span>
        </div>
      </Show>

      {/* Drawdown */}
      <Show when={risk()}>
        <div class="gs-chip">
          <span class="gs-k">DD</span>
          <span
            class="gs-v"
            style={{
              color: (risk()!.drawdown_pct ?? 0) >= 5 ? "var(--red)"
                   : (risk()!.drawdown_pct ?? 0) >= 3 ? "var(--amber)"
                   : "var(--text-secondary)",
            }}
          >
            {fmt(risk()!.drawdown_pct)}%
          </span>
        </div>
      </Show>

      {/* Fast desk */}
      <Show when={fast()}>
        <div class="gs-chip">
          <span
            class="gs-dot"
            style={{
              background: fast()!.running && !fast()!.paused ? "#3fb950" : "var(--slate)",
            }}
          />
          <span class="gs-k" style={{ color: "#3fb950" }}>Fast</span>
          <span class="gs-v">
            {fast()!.paused ? "paused" : fast()!.running ? "live" : "stopped"}
          </span>
          <span style={{ color: "var(--text-muted)", "font-size": "8px" }}>
            {fast()!.trades_today}/3
          </span>
        </div>
      </Show>

      {/* SMC desk */}
      <Show when={smc()}>
        <div class="gs-chip">
          <span
            class="gs-dot"
            style={{
              background: smc()!.running && !smc()!.paused ? "#a78bfa" : "var(--slate)",
            }}
          />
          <span class="gs-k" style={{ color: "#a78bfa" }}>SMC</span>
          <span class="gs-v">
            {smc()!.paused ? "paused" : smc()!.running ? "live" : "stopped"}
          </span>
          <span style={{ color: "var(--text-muted)", "font-size": "8px" }}>
            {smc()!.trades_today}/2
          </span>
        </div>
      </Show>

      {/* Exposure */}
      <Show when={risk()?.combined_exposure != null}>
        <div class="gs-chip">
          <span class="gs-k">Exp</span>
          <span class="gs-v">{fmt(risk()!.combined_exposure, 2)} L</span>
        </div>
      </Show>

      <div style={{ flex: "1" }} />

      {/* Freshness */}
      <span
        style={{
          "font-family": "var(--font-mono)",
          "font-size": "9px",
          color: "var(--text-muted)",
        }}
      >
        {lastSec() != null ? `fresh ${lastSec()}s ago` : "—"}
      </span>
    </div>
  );
};
