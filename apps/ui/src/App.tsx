import type { Component, JSXElement } from "solid-js";
import { Show } from "solid-js";
import { Router, Route } from "@solidjs/router";
import { GlobalStatusStrip } from "./components/GlobalStatusStrip";
import { KillSwitchBanner } from "./components/KillSwitchBanner";
import { AppNav } from "./components/AppNav";
import { BootOverlay } from "./components/BootOverlay";
import { runtimeStore, initRuntimeStore } from "./stores/runtimeStore";

// Active routes
import Operations from "./routes/Operations";

// Routes kept from old UI (will render empty / stub state when their
// endpoints aren't available — preserved for future expansion)
import RuntimeOverview from "./routes/RuntimeOverview";
import Risk from "./routes/Risk";
import FastDesk from "./routes/FastDesk";
import SmcDesk from "./routes/SmcDesk";
import Alerts from "./routes/Alerts";
import Terminal from "./routes/Terminal";
import Ownership from "./routes/Ownership";
import Mode from "./routes/Mode";
import Settings from "./routes/Settings";
import Symbols from "./routes/Symbols";
import Correlation from "./routes/Correlation";
import FastPipeline from "./routes/FastPipeline";

import "./styles/global.css";

function AppLayout(props: { children?: JSXElement }) {
  initRuntimeStore();

  return (
    <>
      <Show when={runtimeStore.bootState !== "ready"}>
        <BootOverlay bootState={runtimeStore.bootState} />
      </Show>

      <div
        style={{
          display: "flex",
          "flex-direction": "column",
          height: "100%",
          width: "100%",
          overflow: "hidden",
        }}
      >
        {/* Top status bar */}
        <GlobalStatusStrip />

        {/* Kill switch banner — visible on every page when active */}
        <KillSwitchBanner />

        <div style={{ display: "flex", flex: "1", overflow: "hidden" }}>
          <AppNav />
          <main
            style={{
              flex: "1",
              display: "flex",
              "flex-direction": "column",
              overflow: "hidden",
              background: "var(--bg-base)",
            }}
          >
            {props.children}
          </main>
        </div>
      </div>
    </>
  );
}

const App: Component = () => (
  <Router root={AppLayout}>
    <Route path="/" component={RuntimeOverview} />
    <Route path="/operations" component={Operations} />
    <Route path="/terminal" component={Terminal} />
    <Route path="/alerts" component={Alerts} />
    <Route path="/risk" component={Risk} />
    <Route path="/fast" component={FastDesk} />
    <Route path="/fast/pipeline" component={FastPipeline} />
    <Route path="/smc" component={SmcDesk} />
    <Route path="/ownership" component={Ownership} />
    <Route path="/mode" component={Mode} />
    <Route path="/symbols" component={Symbols} />
    <Route path="/settings" component={Settings} />
    <Route path="/correlation" component={Correlation} />
  </Router>
);

export default App;
