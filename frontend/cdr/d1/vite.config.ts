/// <reference types="vitest" />
import react from "@vitejs/plugin-react";
import { defineConfig, loadEnv } from "vite";

export default defineConfig(async ({ mode }) => {
  const env = loadEnv(mode, ".", "");
  // Frontend integration (FE-INT): opt-in shared login + common navigation (integration/frontend/cdr-it-session.mjs).
  const itSession = env.CDR_IT_SESSION === "1" && env.CDR_IT_PLUGIN
    ? [(await import(/* @vite-ignore */ env.CDR_IT_PLUGIN)).cdrItSession({ app: "d1" })] : [];
  // Dev server only: /api/* is forwarded to the backend, so the browser stays same-origin
  // and the backend needs no CORS entry for local development.
  const proxyTarget = env.VITE_DEV_PROXY_TARGET || "http://localhost:8000";
  return {
    plugins: [react(), ...itSession],
    server: {
      port: 5173,
      strictPort: true,
      proxy: {
        "/api": { target: proxyTarget, changeOrigin: true, rewrite: (path: string) => path.replace(/^\/api/, "") },
      },
    },
    test: {
      environment: "jsdom",
      globals: true,
      testTimeout: 20_000,  // the lazy app imports of the API-mode screen tests are slow when the machine is busy
      setupFiles: ["./src/test/setup.ts"],
      env: { VITE_DEMO_MODE: "true" },  // screen tests use synthetic demo data explicitly
    },
  };
});
