// D3 frontend skeleton (Phase 0 Step 9). Plain JavaScript on purpose (no @types/node).
//
// * React plugin WITHOUT the React Compiler (owner decision).
// * Dev server on 127.0.0.1 only; /api is proxied to the local D3 API (same-origin from the
//   browser's point of view). No credentials are added by the proxy, EXCEPT the owner-approved
//   DEV-ONLY path (P1-B2): with D3_DEV_TOKEN_FILE set, the dev server (never `vite build`, never
//   production mode) adds a DEV SAMPLE token read from that local file - see scripts/dev-auth.mjs.
// * build.assetsInlineLimit = 0: no asset is inlined as a data: URI (fonts as data: would be
//   blocked by the existing CSP `font-src 'self'`).
import { readFileSync } from "node:fs";
import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";
import { devAuthorization } from "./scripts/dev-auth.mjs";
import { apiProxyTarget } from "./scripts/dev-proxy.mjs";

// Frontend integration (FE-INT): opt-in shared login + common navigation (integration/frontend/cdr-it-session.mjs).
const itSession = process.env.CDR_IT_SESSION === "1" && process.env.CDR_IT_PLUGIN
  ? [(await import(process.env.CDR_IT_PLUGIN)).cdrItSession({ app: "d3" })]
  : [];

export default defineConfig(({ command, mode }) => ({
  plugins: [react(), ...itSession],
  server: {
    host: "127.0.0.1",
    port: 5173,
    strictPort: true,
    proxy: {
      "/api": {
        // 127.0.0.1 only; port from D3_API_PORT (default 8000) - scripts/dev-proxy.mjs
        target: apiProxyTarget(process.env),
        changeOrigin: false,
        configure: (proxy) => {
          proxy.on("proxyReq", (proxyReq) => {
            // Read per request: the short-lived token can be renewed without a restart.
            const header = devAuthorization({
              command,
              mode,
              env: process.env,
              readFile: (path) => readFileSync(path, "utf8"),
            });
            if (header) {
              proxyReq.setHeader("Authorization", header);
            }
          });
        },
      },
    },
  },
  build: {
    outDir: "dist",
    assetsInlineLimit: 0,
    sourcemap: false,
  },
  test: {
    environment: "jsdom",
    include: ["src/**/*.test.{ts,tsx}", "scripts/**/*.test.mjs"],
    restoreMocks: true,
  },
}));
