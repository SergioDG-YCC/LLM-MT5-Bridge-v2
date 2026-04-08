// Runtime store — polls /status every 5 s and drives the boot state machine.
import { onCleanup } from "solid-js";
import { createStore } from "solid-js/store";
import type { BridgeStatus, BootState } from "../types/api";
import { api } from "../api/client";

interface RuntimeStore {
  bootState: BootState;
  status: BridgeStatus | null;
  lastUpdated: string | null;
  reachable: boolean;
}

const [state, setState] = createStore<RuntimeStore>({
  bootState: "launching_ui",
  status: null,
  lastUpdated: null,
  reachable: false,
});

export { state as runtimeStore };

let _pollId: ReturnType<typeof setInterval> | null = null;
let _failCount = 0;

async function pollStatus() {
  try {
    const s = await api.status();
    _failCount = 0;
    setState("status", s);
    setState("lastUpdated", s.updated_at ?? new Date().toISOString());
    setState("reachable", true);
    if (state.bootState !== "ready") {
      setState("bootState", "ready");
    }
  } catch {
    _failCount++;
    setState("reachable", false);
    if (state.bootState === "ready") {
      setState("bootState", "reconnecting");
    } else if (_failCount >= 3) {
      setState("bootState", "degraded_unavailable");
    }
  }
}

export function initRuntimeStore() {
  setState("bootState", "waiting_for_control_plane");
  _failCount = 0;

  void pollStatus();
  _pollId = setInterval(pollStatus, 5_000);

  onCleanup(() => {
    if (_pollId !== null) clearInterval(_pollId);
  });
}
