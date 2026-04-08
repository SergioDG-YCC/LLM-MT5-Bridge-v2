// Operations store — polls /positions every 3 s.
// desk_owner is included in each position from the API; no ownership endpoint needed.
import { onCleanup } from "solid-js";
import { createStore } from "solid-js/store";
import type { PositionRow } from "../types/api";
import { api } from "../api/client";

interface OperationsStore {
  positions: PositionRow[];
  loading: boolean;
  error: string | null;
  lastUpdated: string | null;
}

const [state, setState] = createStore<OperationsStore>({
  positions: [],
  loading: false,
  error: null,
  lastUpdated: null,
});

export { state as operationsStore };

let _pollId: ReturnType<typeof setInterval> | null = null;

async function pollPositions() {
  try {
    const rows = await api.positions();
    setState("positions", rows ?? []);
    setState("error", null);
    setState("lastUpdated", new Date().toISOString());
  } catch (e) {
    setState("error", e instanceof Error ? e.message : "positions poll failed");
  }
}

export function initOperationsStore() {
  setState("loading", true);
  void pollPositions().finally(() => setState("loading", false));
  _pollId = setInterval(pollPositions, 3_000);

  onCleanup(() => {
    if (_pollId !== null) clearInterval(_pollId);
  });
}
