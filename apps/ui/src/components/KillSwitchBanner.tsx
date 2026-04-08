// KillSwitchBanner — rendered in AppLayout above the main content area.
// Visible on every page when kill_switch_active == true.
// Contains the Reset button (POST /kill-switch/reset).
import type { Component } from "solid-js";
import { Show, createSignal } from "solid-js";
import { runtimeStore } from "../stores/runtimeStore";
import { api } from "../api/client";

export const KillSwitchBanner: Component = () => {
  const [resetting, setResetting] = createSignal(false);
  const [error, setError] = createSignal<string | null>(null);

  const isActive = () => runtimeStore.status?.risk?.kill_switch_active === true;

  async function handleReset() {
    if (resetting()) return;
    setResetting(true);
    setError(null);
    try {
      const result = await api.killSwitchReset();
      if (!result.reset) {
        setError(result.message ?? "Reset failed");
      }
      // runtimeStore will pick up the change on next /status poll (within 5 s)
    } catch (e) {
      setError(e instanceof Error ? e.message : "Reset request failed");
    } finally {
      setResetting(false);
    }
  }

  return (
    <Show when={isActive()}>
      <div
        style={{
          display: "flex",
          "align-items": "center",
          gap: "10px",
          padding: "7px 16px",
          background: "rgba(239,68,68,0.12)",
          "border-bottom": "1px solid rgba(239,68,68,0.35)",
          "flex-shrink": "0",
        }}
      >
        {/* Pulsing dot */}
        <span
          style={{
            width: "7px",
            height: "7px",
            "border-radius": "50%",
            background: "var(--red)",
            "box-shadow": "0 0 6px var(--red)",
            "flex-shrink": "0",
            animation: "pulse 1.4s ease-in-out infinite",
          }}
        />

        <span
          style={{
            "font-family": "var(--font-mono)",
            "font-size": "10px",
            "font-weight": "700",
            "text-transform": "uppercase",
            "letter-spacing": "0.08em",
            color: "var(--red)",
            flex: "1",
          }}
        >
          KILL SWITCH ACTIVE — manual reset required
        </span>

        {/* Error message */}
        <Show when={error()}>
          <span
            style={{
              "font-family": "var(--font-mono)",
              "font-size": "9px",
              color: "var(--amber)",
            }}
          >
            {error()}
          </span>
        </Show>

        {/* Reset button */}
        <button
          disabled={resetting()}
          onClick={handleReset}
          style={{
            padding: "3px 12px",
            background: resetting() ? "var(--slate-bg)" : "rgba(239,68,68,0.2)",
            border: "1px solid rgba(239,68,68,0.5)",
            "border-radius": "3px",
            color: resetting() ? "var(--text-muted)" : "var(--red)",
            "font-family": "var(--font-mono)",
            "font-size": "9px",
            "font-weight": "700",
            "text-transform": "uppercase",
            "letter-spacing": "0.06em",
            cursor: resetting() ? "not-allowed" : "pointer",
            "flex-shrink": "0",
          }}
        >
          {resetting() ? "Resetting…" : "Reset"}
        </button>
      </div>
    </Show>
  );
};
