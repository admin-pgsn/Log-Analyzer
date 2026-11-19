// Purpose-built LOCAL test server for the browser CSP check (Phase 0 Step 9).
//
// * Binds 127.0.0.1 on an OS-assigned port (never the Windows-reserved 58078-58177 range).
// * Serves only files under frontend/dist (path normalisation; nothing outside is reachable).
// * Unknown routes without a file extension fall back to index.html (SPA behaviour).
// * /__csp_canary__.html - test-only page with an inline <style> and <script>; the check must
//   see two violations there, proving that violations are detected.
// * /api/cdr/d3/health - fixed stub with the documented development body and header.
//   Every other /api path answers 503 (as when the API is down).
// * EVERY response carries exactly the headers parsed from the existing Nginx snippet.
//   Nothing is added to, removed from or relaxed in the policy.
import { createServer } from "node:http";
import { readFile, stat } from "node:fs/promises";
import { extname, join, normalize, resolve, sep } from "node:path";

const TYPES = {
  ".html": "text/html; charset=utf-8",
  ".js": "text/javascript; charset=utf-8",
  ".mjs": "text/javascript; charset=utf-8",
  ".css": "text/css; charset=utf-8",
  ".json": "application/json",
  ".svg": "image/svg+xml",
  ".png": "image/png",
  ".woff2": "font/woff2",
  ".ico": "image/x-icon",
};

export const CANARY_PATH = "/__csp_canary__.html";
const CANARY_HTML =
  "<!doctype html><html><head><meta charset='utf-8'><title>canary</title>" +
  "<style>body{background:#f00}</style></head><body><p>CSP canary</p>" +
  "<script>window.__canaryRan = true;</script></body></html>";

const HEALTH_BODY = JSON.stringify({
  status: "ok",
  service: "cdr-d3-location-investigation",
  version: "0.1.0",
  sample_data_mode: true,
});

export function startCspServer({ distDir, headers }) {
  const root = resolve(distDir);
  const securityHeaders = Object.fromEntries(
    [...headers.values()].map(({ name, value }) => [name, value]),
  );

  function send(res, status, type, body, extra = {}) {
    res.writeHead(status, { ...securityHeaders, "Content-Type": type, ...extra });
    res.end(body);
  }

  async function handle(req, res) {
    const url = new URL(req.url ?? "/", "http://127.0.0.1");
    const path = decodeURIComponent(url.pathname);
    if (req.method !== "GET" && req.method !== "HEAD") {
      return send(res, 405, "text/plain; charset=utf-8", "method not allowed");
    }
    if (path === CANARY_PATH) {
      return send(res, 200, TYPES[".html"], CANARY_HTML);
    }
    if (path === "/api/cdr/d3/health") {
      return send(res, 200, "application/json", HEALTH_BODY, { "X-D3-Data-Mode": "SAMPLE-D3-v1" });
    }
    if (path.startsWith("/api/")) {
      return send(
        res,
        503,
        "application/json",
        JSON.stringify({ error: { code: "UPSTREAM_UNAVAILABLE", message: "API not running" } }),
      );
    }
    const target = resolve(join(root, normalize(path)));
    if (target !== root && !target.startsWith(root + sep)) {
      return send(res, 404, "text/plain; charset=utf-8", "not found");
    }
    let file = target;
    try {
      if (!(await stat(file)).isFile()) throw new Error("not a file");
    } catch {
      if (extname(path) !== "") {
        return send(res, 404, "text/plain; charset=utf-8", "not found");
      }
      file = join(root, "index.html");
    }
    const type = TYPES[extname(file)] ?? "application/octet-stream";
    return send(res, 200, type, await readFile(file));
  }

  const server = createServer((req, res) => {
    handle(req, res).catch(() => send(res, 500, "text/plain; charset=utf-8", "error"));
  });
  return new Promise((resolvePromise) => {
    server.listen(0, "127.0.0.1", () => {
      const { port } = server.address();
      resolvePromise({ server, origin: `http://127.0.0.1:${port}` });
    });
  });
}
