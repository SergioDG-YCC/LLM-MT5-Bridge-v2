import { defineConfig } from "vite";
import solidPlugin from "vite-plugin-solid";

export default defineConfig({
  plugins: [solidPlugin()],
  server: {
    host: "0.0.0.0", // Expose on LAN
    port: 5173,
    proxy: {
      // All endpoints served by orchestrator/api.py (uvicorn on port 8001)
      "/status":      { target: "http://127.0.0.1:8001", changeOrigin: true },
      "/positions":   { target: "http://127.0.0.1:8001", changeOrigin: true },
      "/kill-switch": { target: "http://127.0.0.1:8001", changeOrigin: true },
      "/outcome-log": { target: "http://127.0.0.1:8001", changeOrigin: true },
    },
  },
  build: {
    target: "esnext",
  },
});
