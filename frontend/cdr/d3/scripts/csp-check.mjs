// Browser-level CSP verification of the production build (Phase 0 Step 9).
//
//   npm run build && npm run check:csp            (report JSON on stdout)
//
// 1. Reads the exact security headers from infra/nginx/snippets/security-headers.conf.
// 2. Serves frontend/dist with exactly those headers (scripts/csp-server.mjs, 127.0.0.1).
// 3. Starts the locally installed Chrome or Edge headless with a temporary profile and drives
//    it through the DevTools protocol (Node 22 built-in WebSocket; no new dependency).
//    `--enable-unsafe-swiftshader` (software WebGL) is used ONLY for this isolated local
//    headless test (owner-approved); never for normal browsing or production.
// 4. Positive control: the canary page MUST produce CSP violations, or the check fails.
// 5. Loads "/" and a case map route; captures, for the page AND worker targets: requests,
//    response headers, CSP issues, securitypolicyviolation events, exceptions, console errors.
//
// Result: PASS (exit 0), FAIL (exit 1) or INCOMPLETE (exit 2 - e.g. worker traffic or WebGL
// could not be verified; never reported as a pass).
import { spawn } from "node:child_process";
import { existsSync, mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";

import { CANARY_PATH, startCspServer } from "./csp-server.mjs";
import { loadNginxHeaders } from "./nginx-headers.mjs";

const HERE = dirname(fileURLToPath(import.meta.url));
const DIST = resolve(HERE, "..", "dist");
// Edge first: it is usually not the developer's everyday browser, which keeps the isolated
// headless instance (own temporary profile) away from a running personal browser session.
const BROWSERS = [
  "C:\\Program Files (x86)\\Microsoft\\Edge\\Application\\msedge.exe",
  "C:\\Program Files\\Microsoft\\Edge\\Application\\msedge.exe",
  "C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe",
];
const CASE_MAP_PATH = "/cases/SAMPLE-CASE-001/map";
const STEP_TIMEOUT_MS = 20000;

const VIOLATION_HOOK = `(() => {
  const store = (globalThis.__d3CspViolations = globalThis.__d3CspViolations || []);
  globalThis.addEventListener("securitypolicyviolation", (e) => {
    store.push({ directive: e.effectiveDirective || e.violatedDirective, blocked: String(e.blockedURI || "") });
  });
})();`;

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

class Cdp {
  constructor(url) {
    this.ws = new WebSocket(url);
    this.nextId = 1;
    this.pending = new Map();
    this.listeners = [];
    this.ws.addEventListener("message", (event) => {
      const msg = JSON.parse(String(event.data));
      if (msg.id && this.pending.has(msg.id)) {
        const { resolve: ok, reject, timer } = this.pending.get(msg.id);
        clearTimeout(timer);
        this.pending.delete(msg.id);
        if (msg.error) reject(new Error(`${msg.error.message}`));
        else ok(msg.result);
      } else if (msg.method) {
        for (const fn of this.listeners) fn(msg);
      }
    });
  }

  opened() {
    return new Promise((ok, fail) => {
      this.ws.addEventListener("open", () => ok(), { once: true });
      this.ws.addEventListener("error", () => fail(new Error("DevTools connection failed")), {
        once: true,
      });
    });
  }

  send(method, params = {}, sessionId) {
    const id = this.nextId++;
    const message = { id, method, params };
    if (sessionId) message.sessionId = sessionId;
    return new Promise((ok, reject) => {
      const timer = setTimeout(() => {
        this.pending.delete(id);
        reject(new Error(`timeout: ${method}`));
      }, STEP_TIMEOUT_MS);
      this.pending.set(id, { resolve: ok, reject, timer });
      this.ws.send(JSON.stringify(message));
    });
  }

  on(fn) {
    this.listeners.push(fn);
  }
}

function findBrowser() {
  const path = BROWSERS.find((candidate) => existsSync(candidate));
  if (!path) throw new Error("no locally installed Chrome or Edge found");
  return path;
}

function launch(executable, profile) {
  const args = [
    "--headless=new",
    "--remote-debugging-port=0",
    `--user-data-dir=${profile}`,
    "--no-first-run",
    "--no-default-browser-check",
    "--disable-extensions",
    "--disable-background-networking",
    "--disable-component-update",
    "--disable-sync",
    "--disable-default-apps",
    "--disable-features=Translate,OptimizationHints,MediaRouter,AutofillServerCommunication",
    "--enable-unsafe-swiftshader",
    "--use-angle=swiftshader",
    "about:blank",
  ];
  const child = spawn(executable, args, { stdio: ["ignore", "ignore", "pipe"] });
  return new Promise((ok, fail) => {
    let buffer = "";
    const timer = setTimeout(() => fail(new Error("browser did not start")), STEP_TIMEOUT_MS);
    child.stderr.on("data", (chunk) => {
      buffer += chunk;
      const match = /DevTools listening on (ws:\/\/\S+)/.exec(buffer);
      if (match) {
        clearTimeout(timer);
        ok({ child, wsUrl: match[1] });
      }
    });
    child.on("exit", () => fail(new Error("browser exited during start-up")));
  });
}

function headerValue(headers, name) {
  for (const [key, value] of Object.entries(headers ?? {})) {
    if (key.toLowerCase() === name) return value;
  }
  return undefined;
}

export async function runCspCheck() {
  const expected = loadNginxHeaders();
  const expectedCsp = expected.get("content-security-policy").value;
  const { server, origin } = await startCspServer({ distDir: DIST, headers: expected });
  const executable = findBrowser();
  const profile = mkdtempSync(join(tmpdir(), "d3-csp-profile-"));
  const { child, wsUrl } = await launch(executable, profile);
  const cdp = new Cdp(wsUrl);
  await cdp.opened();
  const report = { browser: executable, origin, expected_csp: expectedCsp, phases: {} };

  const state = {
    sessions: new Map(), // sessionId -> { type, url }
    requests: [],
    responses: [],
    failures: [],
    issues: [],
    exceptions: [],
    consoleErrors: [],
    loads: [],
    workerNetwork: [], // { sessionId, ok }
  };

  cdp.on((msg) => {
    const sid = msg.sessionId;
    const p = msg.params ?? {};
    switch (msg.method) {
      case "Target.attachedToTarget":
        state.sessions.set(p.sessionId, { type: p.targetInfo.type, url: p.targetInfo.url });
        void setUpChild(p.sessionId, p.targetInfo.type);
        break;
      case "Network.requestWillBeSent":
        state.requests.push({ sid, url: p.request.url, type: p.type });
        break;
      case "Network.responseReceived":
        state.responses.push({ sid, url: p.response.url, type: p.type, headers: p.response.headers });
        break;
      case "Network.loadingFailed":
        state.failures.push({ sid, error: p.errorText, blocked: p.blockedReason ?? null });
        break;
      case "Audits.issueAdded":
        if (p.issue?.code === "ContentSecurityPolicyIssue") {
          const d = p.issue.details?.contentSecurityPolicyIssueDetails ?? {};
          state.issues.push({ sid, directive: d.violatedDirective, type: d.contentSecurityPolicyViolationType });
        }
        break;
      case "Runtime.exceptionThrown":
        state.exceptions.push({ sid, text: p.exceptionDetails?.exception?.description ?? p.exceptionDetails?.text });
        break;
      case "Runtime.consoleAPICalled":
        if (p.type === "error") {
          state.consoleErrors.push({ sid, text: (p.args ?? []).map((a) => a.value ?? a.description).join(" ") });
        }
        break;
      case "Page.loadEventFired":
        state.loads.push(sid);
        break;
      default:
        break;
    }
  });

  async function setUpChild(sessionId, type) {
    try {
      if (type === "worker" || type === "shared_worker" || type === "service_worker") {
        let networkOk = true;
        try {
          await cdp.send("Network.enable", {}, sessionId);
        } catch {
          networkOk = false;
        }
        state.workerNetwork.push({ sessionId, ok: networkOk });
        await cdp.send("Runtime.enable", {}, sessionId);
        await cdp.send("Runtime.evaluate", { expression: VIOLATION_HOOK }, sessionId);
      }
    } finally {
      await cdp.send("Runtime.runIfWaitingForDebugger", {}, sessionId).catch(() => undefined);
    }
  }

  const { targetId } = await cdp.send("Target.createTarget", { url: "about:blank" });
  const { sessionId: page } = await cdp.send("Target.attachToTarget", { targetId, flatten: true });
  for (const domain of ["Page", "Network", "Runtime", "Log", "Audits"]) {
    await cdp.send(`${domain}.enable`, {}, page);
  }
  await cdp.send("Page.addScriptToEvaluateOnNewDocument", { source: VIOLATION_HOOK }, page);
  await cdp.send(
    "Target.setAutoAttach",
    { autoAttach: true, waitForDebuggerOnStart: true, flatten: true },
    page,
  );

  async function evaluate(expression, sessionId = page) {
    const { result } = await cdp.send("Runtime.evaluate", { expression, returnByValue: true }, sessionId);
    return result?.value;
  }

  async function navigate(path) {
    const before = state.loads.length;
    await cdp.send("Page.navigate", { url: origin + path }, page);
    const deadline = Date.now() + STEP_TIMEOUT_MS;
    while (state.loads.length === before && Date.now() < deadline) await sleep(100);
  }

  async function waitFor(expression, done, timeoutMs = STEP_TIMEOUT_MS) {
    const deadline = Date.now() + timeoutMs;
    let value;
    while (Date.now() < deadline) {
      value = await evaluate(expression);
      if (done(value)) return value;
      await sleep(200);
    }
    return value;
  }

  try {
    // ---- positive control (canary) ----
    await navigate(CANARY_PATH);
    await sleep(800);
    const canaryViolations = (await evaluate("globalThis.__d3CspViolations || []")) ?? [];
    const canaryRan = await evaluate("globalThis.__canaryRan === true");
    report.phases.canary = {
      violations: canaryViolations,
      inline_script_executed: canaryRan,
      csp_issues: state.issues.length,
    };

    // reset collectors for the real pages
    const mark = {
      requests: state.requests.length,
      responses: state.responses.length,
      issues: state.issues.length,
      exceptions: state.exceptions.length,
      consoleErrors: state.consoleErrors.length,
    };

    // ---- home ----
    await navigate("/");
    const dataMode = await waitFor(
      "document.querySelector('[data-mode]')?.getAttribute('data-mode')",
      (v) => v && v !== "checking",
    );
    const homeViolations = (await evaluate("globalThis.__d3CspViolations || []")) ?? [];

    // ---- case map ----
    await navigate(CASE_MAP_PATH);
    const mapStatus = await waitFor(
      "document.querySelector('[data-map-status]')?.getAttribute('data-map-status')",
      (v) => v && v !== "starting",
    );
    await sleep(2000); // let the worker start and settle
    const mapViolations = (await evaluate("globalThis.__d3CspViolations || []")) ?? [];
    const workerSessions = [...state.sessions].filter(([, s]) => s.type.endsWith("worker"));
    const workerViolations = [];
    for (const [sid] of workerSessions) {
      const v = await evaluate("globalThis.__d3CspViolations || []", sid).catch(() => null);
      if (Array.isArray(v)) workerViolations.push(...v);
    }

    const requests = state.requests.slice(mark.requests);
    const responses = state.responses.slice(mark.responses);
    const external = requests.filter(
      (r) => !r.url.startsWith(origin + "/") && !r.url.startsWith("blob:") && !r.url.startsWith("data:"),
    );
    const documentResponses = responses.filter((r) => r.type === "Document");
    const headerMismatches = documentResponses
      .filter((r) => headerValue(r.headers, "content-security-policy") !== expectedCsp)
      .map((r) => r.url);
    const otherHeaderMismatches = [];
    for (const r of documentResponses) {
      for (const [key, { value }] of expected) {
        if (headerValue(r.headers, key) !== value) otherHeaderMismatches.push(`${r.url} ${key}`);
      }
    }
    const workerScript = responses.filter((r) => /maplibre-gl-worker/.test(r.url));
    const workerScriptCspOk =
      workerScript.length > 0 &&
      workerScript.every((r) => headerValue(r.headers, "content-security-policy") === expectedCsp);

    report.phases.pages = {
      data_mode: dataMode,
      map_status: mapStatus,
      requests: requests.map((r) => `${r.type} ${r.url}`),
      external_requests: external.map((r) => r.url),
      document_responses: documentResponses.length,
      csp_header_mismatches: headerMismatches,
      other_header_mismatches: otherHeaderMismatches,
      page_violations: [...homeViolations, ...mapViolations],
      worker_violations: workerViolations,
      csp_issues: state.issues.slice(mark.issues),
      exceptions: state.exceptions.slice(mark.exceptions),
      console_errors: state.consoleErrors.slice(mark.consoleErrors),
      worker_targets: workerSessions.map(([, s]) => s.url),
      worker_network_enabled: state.workerNetwork.map((w) => w.ok),
      worker_script_responses: workerScript.map((r) => `${r.type} ${r.url}`),
      worker_script_csp_header_ok: workerScriptCspOk,
    };

    const failures = [];
    const incomplete = [];
    const canaryDirectives = canaryViolations.map((v) => v.directive).join(" ");
    if (!/style-src/.test(canaryDirectives) || !/script-src/.test(canaryDirectives) || canaryRan) {
      failures.push("canary: inline style/script violations were not both detected");
    }
    if (documentResponses.length === 0) failures.push("no document response captured");
    if (headerMismatches.length) failures.push("document response without the exact CSP header");
    if (otherHeaderMismatches.length) failures.push("document response missing a security header");
    if (external.length) failures.push("request outside the test origin");
    if (report.phases.pages.page_violations.length || workerViolations.length) {
      failures.push("CSP violation on an application page");
    }
    if (report.phases.pages.csp_issues.length) failures.push("browser reported a CSP issue");
    if (report.phases.pages.exceptions.length) failures.push("uncaught exception");
    if (dataMode !== "sample") failures.push(`data-mode banner state ${dataMode}`);
    if (mapStatus === "error") failures.push("map reported an error");
    if (mapStatus === "webgl-unavailable") incomplete.push("WebGL unavailable - map runtime not verified");
    if (mapStatus === "ready") {
      if (workerSessions.length === 0) incomplete.push("no worker target captured");
      else if (!state.workerNetwork.every((w) => w.ok)) incomplete.push("worker network capture not available");
      if (!workerScriptCspOk) incomplete.push("worker script response with the exact CSP header not captured");
    }
    const unexpectedConsole = report.phases.pages.console_errors.filter(
      (e) => !(mapStatus === "webgl-unavailable" && /webgl/i.test(e.text ?? "")),
    );
    if (unexpectedConsole.length) failures.push("console errors");

    report.failures = failures;
    report.incomplete = incomplete;
    report.result = failures.length ? "FAIL" : incomplete.length ? "INCOMPLETE" : "PASS";
    return report;
  } finally {
    // Cleanup never replaces the result: wait for the browser to exit, then remove the
    // temporary profile; a cleanup problem is recorded in the report, not thrown.
    const exited = new Promise((ok) => {
      if (child.exitCode !== null) ok();
      else child.once("exit", () => ok());
    });
    await cdp.send("Browser.close").catch(() => undefined);
    await Promise.race([exited, sleep(10000)]);
    if (child.exitCode === null) child.kill();
    server.close();
    try {
      rmSync(profile, { recursive: true, force: true, maxRetries: 10, retryDelay: 300 });
      report.profile_cleanup = "removed";
    } catch (error) {
      report.profile_cleanup = `not removed (${error.code ?? "error"}): ${profile}`;
    }
  }
}

if (process.argv[1] && resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  const reportPath = process.argv.includes("--report")
    ? process.argv[process.argv.indexOf("--report") + 1]
    : null;
  runCspCheck()
    .then((report) => {
      const text = JSON.stringify(report, null, 2);
      console.log(text);
      if (reportPath) writeFileSync(reportPath, text);
      process.exit(report.result === "PASS" ? 0 : report.result === "FAIL" ? 1 : 2);
    })
    .catch((error) => {
      console.error(`CSP check could not run: ${error.message}`);
      process.exit(1);
    });
}
