import { fileURLToPath } from "node:url";

import react from "@vitejs/plugin-react";
import { defineConfig, type Plugin } from "vite";

import { cssScope } from "./scripts/css-scope.ts";

// The CDR Analysis screens (import, search, location) are a second page of this project, built on their own and served by the host at
// /cdr-ui/ (base below). Page: cdr.html (index.html is the main app's). Code: the cdr-* folders of src, entry src/app/cdr-shell/main.tsx. Build settings: env-cdr/.env.production.
// Build output goes to `dist-cdr/`; the host's copy is `frontend/cdr-dist` (see docs/CDR_FRONTEND.md: CDR_OUT_DIR).
const apiProxy = { "/api": { target: process.env.VITE_DEV_PROXY_TARGET || "http://127.0.0.1:9000", changeOrigin: false } };

/** The host serves the build's index.html, but the page's source file is cdr.html. */
function cdrPage(): Plugin {
  return {
    name: "cdr-page",
    // Build: emit the page as index.html (after the HTML plugin has emitted it).
    generateBundle: {
      order: "post",
      handler(_options, bundle) {
        const page = bundle["cdr.html"];
        if (!page || page.type !== "asset") return;
        // Rolldown does not accept changes to a bundle entry, so the page is emitted again under its host name.
        this.emitFile({ type: "asset", fileName: "index.html", source: page.source });
        delete bundle["cdr.html"];
      },
    },
    // Development: every address that is not a file or a build resource opens the CDR page (not the main app's index.html).
    configureServer(server) {
      server.middlewares.use((req, _res, next) => {
        const url = req.url ?? "";
        const path = url.split("?")[0];
        const resource = path.startsWith("/@") || path.startsWith("/src/") || path.startsWith("/node_modules/") || path.startsWith("/api");
        if (req.method === "GET" && !resource && !/\.[a-z0-9]+$/i.test(path)) req.url = "/cdr.html" + url.slice(path.length);
        next();
      });
    },
  };
}

export default defineConfig(({ command }) => ({
  base: command === "build" || process.argv.includes("preview") ? "/cdr-ui/" : "/", // `vite preview` serves a build: same base as the host
  plugins: [react(), cdrPage()],
  publicDir: "public-cdr", // the shared shell (cdr-workspace-shell.js|css); not the main app's public/
  envDir: "env-cdr", // .env.production / .env.development of the CDR screens (the main app's build does not read them)
  // An inline PostCSS configuration replaces postcss.config.cjs (the main app's Mantine preset): these stylesheets get only the module scoping.
  css: { postcss: { plugins: [cssScope()] } },
  server: {
    host: "127.0.0.1",
    port: 5174, // the main app's dev server uses 5173
    strictPort: true,
    // Development against the running host application (docker compose --profile app up): its session cookie is not shared with this
    // origin, so most screens need the host's own page first; VITE_DEV_PROXY_TARGET changes where /api goes.
    proxy: apiProxy,
  },
  preview: { host: "127.0.0.1", port: 4173, strictPort: true, proxy: apiProxy },
  build: {
    outDir: process.env.CDR_OUT_DIR || "dist-cdr",
    emptyOutDir: true,
    chunkSizeWarningLimit: 1500,
    manifest: true,
    rollupOptions: { input: fileURLToPath(new URL("./cdr.html", import.meta.url)) },
  },
}));
