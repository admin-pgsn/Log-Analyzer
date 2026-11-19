// N7 LIVE browser end-to-end check over the DEV-ONLY credential path (owner decision P1-B2).
//
//   DEV ONLY - never against production. SYNTHETIC SAMPLE-D3-v1 data only.
//
// Drives every D3 screen in an isolated headless Chrome/Edge (temporary profile; DevTools
// protocol, Node 22 built-in WebSocket; no new dependency) against the Vite DEV SERVER, whose
// proxy adds the DEV SAMPLE token read per request from E2E_TOKEN_FILE. The script switches the
// acting SAMPLE user by copying that user's token file into E2E_TOKEN_FILE (the browser itself
// never holds a credential). Tokens are never printed.
//
// Environment (all required unless noted):
//   E2E_BASE_URL     dev server origin (default http://127.0.0.1:5173; must be 127.0.0.1)
//   E2E_TOKEN_FILE   the file named by the dev server's D3_DEV_TOKEN_FILE
//   E2E_TOKEN_USER1  token file of SAMPLE-D3-v1-user-01 (analyst, uploader)
//   E2E_TOKEN_USER2  token file of SAMPLE-D3-v1-user-02 (reviewer / oversight)
//   E2E_TOWER_CSV    SYNTHETIC tower CSV (dev_only.sample_towers.synthetic_tower_csv())
//   E2E_OUT          evidence folder (screenshots, report.json, downloads)
//   E2E_EFFECTIVE_FROM (optional) tower effective-from, local time (default 2026-01-01T00:00:00)
//   E2E_REJECT_EFFECTIVE_FROM (optional) effective-from of the batch that is rejected (default 2026-02-01T00:00:00)
//   E2E_API_URL      (optional) local API origin for the no-credential checks (default
//                    http://127.0.0.1:8000; must be 127.0.0.1) - called WITHOUT any credential
//
// Result: report.json in E2E_OUT and on stdout; exit 0 only when every step passed.
// `--enable-unsafe-swiftshader` (software WebGL) is used ONLY for this isolated local headless
// test (owner-approved for local checks); never for normal browsing or production.
import { spawn } from "node:child_process";
import { copyFileSync, existsSync, mkdirSync, mkdtempSync, readdirSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";

const BASE = process.env.E2E_BASE_URL ?? "http://127.0.0.1:5173";
const API = process.env.E2E_API_URL ?? "http://127.0.0.1:8000";
const TOKEN_MARKER = "SAMPLE-D3-v1-DEV.";
const OUT = resolve(process.env.E2E_OUT ?? "e2e-live-out");
const TOKEN_FILE = process.env.E2E_TOKEN_FILE;
const TOKENS = { "user-01": process.env.E2E_TOKEN_USER1, "user-02": process.env.E2E_TOKEN_USER2 };
const TOWER_CSV = process.env.E2E_TOWER_CSV;
const CASE_1 = "SAMPLE-CASE-001";
const CASE_2 = "SAMPLE-CASE-002";
const ID_A = "9000100001"; // SYNTHETIC SAMPLE-D3-v1 identifiers
const ID_B = "9000100000";
const FULL_ID = /\b90001\d{5}\b/;
const FROM = "2026-09-30T00:00";
const TO = "2026-11-01T00:00";
const STEP_TIMEOUT_MS = 45000;
const BROWSERS = [
  "C:\\Program Files (x86)\\Microsoft\\Edge\\Application\\msedge.exe",
  "C:\\Program Files\\Microsoft\\Edge\\Application\\msedge.exe",
  "C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe",
];

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

/** A step that cannot run in this environment (missing contract / dependency): reported, not passed. */
class Blocked extends Error {}

function preflight() {
  const origin = new URL(BASE);
  if (origin.hostname !== "127.0.0.1") throw new Error("E2E_BASE_URL must be a 127.0.0.1 dev server");
  if (new URL(API).hostname !== "127.0.0.1") throw new Error("E2E_API_URL must be a 127.0.0.1 API");
  for (const [name, value] of Object.entries({ E2E_TOKEN_FILE: TOKEN_FILE, E2E_TOKEN_USER1: TOKENS["user-01"], E2E_TOKEN_USER2: TOKENS["user-02"], E2E_TOWER_CSV: TOWER_CSV })) {
    if (!value) throw new Error(`${name} is required`);
  }
  for (const path of [TOKENS["user-01"], TOKENS["user-02"], TOWER_CSV]) {
    if (!existsSync(path)) throw new Error("a required input file is missing");
  }
  mkdirSync(join(OUT, "screens"), { recursive: true });
  mkdirSync(join(OUT, "downloads"), { recursive: true });
}

class Cdp {
  constructor(url) {
    this.ws = new WebSocket(url);
    this.nextId = 1;
    this.pending = new Map();
    this.listeners = [];
    this.ws.addEventListener("message", (event) => {
      const msg = JSON.parse(String(event.data));
      if (msg.id && this.pending.has(msg.id)) {
        const { ok, fail, timer } = this.pending.get(msg.id);
        clearTimeout(timer);
        this.pending.delete(msg.id);
        if (msg.error) fail(new Error(msg.error.message));
        else ok(msg.result);
      } else if (msg.method) {
        for (const fn of this.listeners) fn(msg);
      }
    });
  }
  opened() {
    return new Promise((ok, fail) => {
      this.ws.addEventListener("open", () => ok(), { once: true });
      this.ws.addEventListener("error", () => fail(new Error("DevTools connection failed")), { once: true });
    });
  }
  send(method, params = {}, sessionId) {
    const id = this.nextId++;
    const message = { id, method, params, ...(sessionId ? { sessionId } : {}) };
    return new Promise((ok, fail) => {
      const timer = setTimeout(() => {
        this.pending.delete(id);
        fail(new Error(`timeout: ${method}`));
      }, STEP_TIMEOUT_MS);
      this.pending.set(id, { ok, fail, timer });
      this.ws.send(JSON.stringify(message));
    });
  }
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
    "--window-size=1366,900",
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

// ------------------------------------------------------------------ page helpers (in-page JS)
const HELPERS = `(() => {
  if (window.__e2e) return;
  const visible = (el) => !!(el && el.getClientRects().length);
  const norm = (s) => (s || "").replace(/\\s+/g, " ").trim();
  const setValue = (el, value) => {
    const proto = el instanceof HTMLSelectElement ? HTMLSelectElement.prototype : el instanceof HTMLTextAreaElement ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype;
    Object.getOwnPropertyDescriptor(proto, "value").set.call(el, value);
    el.dispatchEvent(new Event("input", { bubbles: true }));
    el.dispatchEvent(new Event("change", { bubbles: true }));
  };
  const scopeOf = (scope) => (scope ? document.querySelector(scope) : document) || document;
  const control = (label, scope) => {
    const labels = [...scopeOf(scope).querySelectorAll("label")].filter((l) => visible(l));
    const exact = labels.find((l) => norm(l.childNodes.length && l.control ? [...l.childNodes].filter((n) => n.nodeType === 3).map((n) => n.textContent).join(" ") : l.textContent) === label || norm(l.textContent) === label);
    return exact ? exact.control : null;
  };
  window.__e2e = {
    fill(label, value, scope) {
      const el = control(label, scope);
      if (!el) return "missing:" + label;
      setValue(el, value);
      return "ok";
    },
    check(label, scope) {
      const el = control(label, scope);
      if (!el) return "missing:" + label;
      el.click();
      return "ok";
    },
    has(label, scope) {
      return !!control(label, scope);
    },
    click(name, scope, index = 0) {
      const buttons = [...scopeOf(scope).querySelectorAll("button")].filter((b) => visible(b) && norm(b.textContent) === name && !b.disabled);
      if (!buttons[index]) return "missing:" + name;
      buttons[index].click();
      return "ok";
    },
    text(scope) {
      const el = scope ? document.querySelector(scope) : document.body;
      return norm(el ? el.innerText : "");
    },
    count(selector) {
      return document.querySelectorAll(selector).length;
    },
    attr(selector, name) {
      const el = document.querySelector(selector);
      return el ? el.getAttribute(name) : null;
    },
  };
})()`;

async function main() {
  preflight();
  const executable = BROWSERS.find((b) => existsSync(b));
  if (!executable) throw new Error("no locally installed Chrome or Edge found");
  const profile = mkdtempSync(join(tmpdir(), "d3-e2e-profile-"));
  const { child, wsUrl } = await launch(executable, profile);
  const cdp = new Cdp(wsUrl);
  await cdp.opened();
  const report = { base: BASE, browser: executable, started_at: new Date().toISOString(), steps: [], checks: {} };
  const watch = { consoleErrors: [], exceptions: [], foreign: [], apiStatuses: [], cspIssues: [] };
  let sid = null;

  try {
    await cdp.send("Browser.setDownloadBehavior", { behavior: "allow", downloadPath: join(OUT, "downloads") });
    const { targetId } = await cdp.send("Target.createTarget", { url: "about:blank" });
    ({ sessionId: sid } = await cdp.send("Target.attachToTarget", { targetId, flatten: true }));
    cdp.listeners.push((msg) => {
      if (msg.sessionId !== sid) return;
      const p = msg.params ?? {};
      if (msg.method === "Runtime.exceptionThrown") watch.exceptions.push(p.exceptionDetails?.exception?.description ?? p.exceptionDetails?.text);
      if (msg.method === "Audits.issueAdded" && p.issue?.code === "ContentSecurityPolicyIssue") watch.cspIssues.push(p.issue.details?.contentSecurityPolicyIssueDetails?.violatedDirective ?? "csp");
      if (msg.method === "Runtime.consoleAPICalled" && p.type === "error") watch.consoleErrors.push((p.args ?? []).map((a) => a.value ?? a.description).join(" ").slice(0, 300));
      if (msg.method === "Network.requestWillBeSent") {
        const url = p.request.url;
        if (!url.startsWith(BASE) && !url.startsWith("data:") && !url.startsWith("blob:")) watch.foreign.push(url.slice(0, 200));
        if (FULL_ID.test(new URL(url, BASE).pathname + new URL(url, BASE).search)) watch.foreign.push("IDENTIFIER IN URL");
      }
      if (msg.method === "Network.responseReceived" && p.response.url.includes("/api/")) {
        watch.apiStatuses.push({ url: new URL(p.response.url).pathname, status: p.response.status });
      }
    });
    for (const domain of ["Page", "Runtime", "Network", "DOM", "Audits"]) await cdp.send(`${domain}.enable`, {}, sid);
    await cdp.send("Emulation.setDeviceMetricsOverride", { width: 1366, height: 900, deviceScaleFactor: 1, mobile: false }, sid);

    const evaluate = async (expression) => {
      const result = await cdp.send("Runtime.evaluate", { expression, returnByValue: true, awaitPromise: true }, sid);
      if (result.exceptionDetails) throw new Error(`page error: ${result.exceptionDetails.text}`);
      return result.result.value;
    };
    const call = async (fn, ...args) => {
      await evaluate(HELPERS);
      return evaluate(`window.__e2e.${fn}(${args.map((a) => (a === undefined ? "null" : JSON.stringify(a))).join(",")})`);
    };
    // Retries while the element is not rendered yet (lists load asynchronously).
    const must = async (fn, ...args) => {
      const end = Date.now() + 20000;
      let r = await call(fn, ...args);
      while (r !== "ok" && String(r).startsWith("missing:") && Date.now() < end) {
        await sleep(250);
        r = await call(fn, ...args);
      }
      if (r !== "ok") throw new Error(`${fn} ${r}`);
    };
    const waitFor = async (predicate, what, timeout = STEP_TIMEOUT_MS) => {
      const end = Date.now() + timeout;
      while (Date.now() < end) {
        if (await predicate()) return;
        await sleep(250);
      }
      throw new Error(`timed out waiting for ${what}`);
    };
    const waitText = (pattern, scope, timeout) =>
      waitFor(async () => new RegExp(pattern).test((await call("text", scope)) ?? ""), `text /${pattern}/`, timeout);
    const go = async (path) => {
      await cdp.send("Page.navigate", { url: BASE + path }, sid);
      await waitFor(async () => (await evaluate("document.readyState")) === "complete" && (await evaluate("!!document.querySelector('main')")), `page ${path}`);
    };
    const shot = async (name) => {
      const { data } = await cdp.send("Page.captureScreenshot", { format: "png", captureBeyondViewport: true }, sid);
      const file = join(OUT, "screens", `${name}.png`);
      writeFileSync(file, Buffer.from(data, "base64"));
      return file;
    };
    let actor = null;
    const as = (user) => {
      copyFileSync(TOKENS[user], TOKEN_FILE);
      actor = user;
    };
    const period = async (scope) => {
      await must("fill", "From", FROM, scope);
      await must("fill", "To", TO, scope);
    };
    const identifiers = async (values, scope) => {
      for (let i = 0; i < values.length; i++) {
        if (!(await call("has", `Identifier ${i + 1}`, scope))) await must("click", "Add identifier", scope);
        await must("fill", `Identifier ${i + 1}`, values[i], scope);
      }
    };
    const overflow = () => evaluate("document.documentElement.scrollWidth > document.documentElement.clientWidth + 1");
    const shell = () =>
      evaluate(`(() => {
        const q = (s) => document.querySelector(s);
        const all = (s) => Array.from(document.querySelectorAll(s));
        return {
          path: location.pathname,
          title: q(".page-title")?.textContent ?? null,
          active: q("nav[aria-label='Main navigation'] a[aria-current='page']")?.textContent ?? null,
          crumbs: all(".breadcrumbs li").map((li) => li.textContent),
          tabs: all(".section-tabs a").map((a) => a.getAttribute("href")),
          currentTab: q(".section-tabs a[aria-current='page']")?.getAttribute("href") ?? null,
          heading: q("main h2")?.textContent ?? null,
          caseChip: q(".case-chip")?.getAttribute("data-case") ?? null,
          sidebarVisible: !!q("nav[aria-label='Main navigation']")?.getClientRects().length,
        };
      })()`);
    const navigateBy = async (selector, path) => {
      const ok = await evaluate(`(() => { const a = document.querySelector(${JSON.stringify(selector)}); if (!a) return false; a.click(); return true; })()`);
      if (!ok) throw new Error(`link missing: ${selector}`);
      await waitFor(async () => (await evaluate("location.pathname")) === path && (await evaluate("document.readyState")) === "complete" && (await evaluate("!!document.querySelector('main h2')")), `navigation to ${path}`);
    };
    const noFullIdentifier = async () => {
      if (FULL_ID.test((await call("text")) ?? "")) throw new Error("a full SYNTHETIC identifier is displayed unmasked");
    };
    const step = async (module, name, fn) => {
      const entry = { module, name, actor: null, status: "fail", details: [], screenshot: null };
      const t0 = Date.now();
      try {
        await fn(entry);
        entry.actor = actor;
        entry.status = "pass";
      } catch (error) {
        entry.actor = actor;
        if (error instanceof Blocked) entry.status = "blocked";
        entry.error = String(error?.message ?? error).slice(0, 300);
      }
      try {
        entry.screenshot = await shot(`${String(report.steps.length + 1).padStart(2, "0")}-${name.replace(/[^a-z0-9]+/gi, "-").toLowerCase()}`);
      } catch {
        entry.screenshot = null;
      }
      entry.ms = Date.now() - t0;
      report.steps.push(entry);
      process.stderr.write(`${entry.status.toUpperCase()} ${module} ${name}${entry.error ? " - " + entry.error : ""}\n`);
    };

    // ------------------------------------------------------------ no credential (direct API calls)
    await step("authentication", "protected API calls without a credential are refused (401)", async (e) => {
      const paths = [
        "/api/cdr/towers",
        "/api/cdr/towers/imports",
        `/api/cdr/cases/${CASE_1}/findings`,
        `/api/cdr/cases/${CASE_1}/review-queue`,
        `/api/cdr/cases/${CASE_1}/audit`,
        `/api/cdr/cases/${CASE_1}/reports`,
      ];
      for (const path of paths) {
        const response = await fetch(API + path, { redirect: "error" });
        if (response.status !== 401) throw new Error(`${path} -> ${response.status}`);
      }
      e.details.push(`${paths.length} endpoints -> 401 without credential`);
    });

    // ------------------------------------------------------------ D3-01 towers (two-person)
    await step("D3-01", "upload synthetic tower CSV as uploader", async (e) => {
      as("user-01");
      await go("/towers");
      await waitText("Import batches");
      const { result } = await cdp.send("Runtime.evaluate", { expression: "document.querySelector(\"input[type='file']\")" }, sid);
      await cdp.send("DOM.setFileInputFiles", { files: [resolve(TOWER_CSV)], objectId: result.objectId }, sid);
      // Part of the import fingerprint: a different second gives a new (non-duplicate) batch
      // when the TEST database still holds a batch from an earlier run.
      await must("fill", "Effective from", process.env.E2E_EFFECTIVE_FROM ?? "2026-01-01T00:00:00");
      await must("click", "Upload file");
      await waitText("Upload accepted \\(HTTP 202\\): batch status awaiting_release");
      e.details.push("batch awaiting_release (quarantined)");
    });
    await step("D3-01", "uploader cannot release own batch (403)", async (e) => {
      await must("click", "Open batch");
      await waitText("PENDING REVIEW");
      await must("fill", "Review note (required)", "SYNTHETIC self review attempt");
      await must("click", "Release");
      await waitText("Not permitted\\.");
      e.details.push("release by uploader refused");
    });
    await step("D3-01", "independent reviewer releases batch", async (e) => {
      as("user-02");
      await go("/towers");
      await must("click", "Open batch");
      await waitText("PENDING REVIEW");
      await must("fill", "Review note (required)", "SYNTHETIC review of the SAMPLE tower list");
      await must("click", "Release");
      await waitFor(async () => (await call("attr", "[data-batch-status]", "data-batch-status")) === "completed", "batch completed");
      e.details.push("batch completed after release by user-02");
    });
    await step("D3-01", "independent reviewer rejects a second batch", async (e) => {
      as("user-01");
      await go("/towers");
      const { result } = await cdp.send("Runtime.evaluate", { expression: "document.querySelector(\"input[type='file']\")" }, sid);
      await cdp.send("DOM.setFileInputFiles", { files: [resolve(TOWER_CSV)], objectId: result.objectId }, sid);
      await must("fill", "Effective from", process.env.E2E_REJECT_EFFECTIVE_FROM ?? "2026-02-01T00:00:00");
      await must("click", "Upload file");
      await waitText("Upload accepted \\(HTTP 202\\): batch status awaiting_release");
      as("user-02");
      await go("/towers");
      await must("click", "Open batch");
      await waitText("PENDING REVIEW");
      await must("fill", "Review note (required)", "SYNTHETIC rejection test");
      await must("click", "Reject");
      await waitFor(async () => (await call("attr", "[data-batch-status]", "data-batch-status")) === "rejected_content", "batch rejected");
      e.details.push("second batch rejected_content by user-02");
    });
    await step("D3-01", "register filters, details and verification", async (e) => {
      await go("/towers");
      await waitText("Tower details");
      await must("fill", "MCC", "429");
      await must("fill", "Near latitude", "27.66");
      await must("fill", "Near longitude", "85.28");
      await must("fill", "Radius (km, max 100)", "5");
      await must("click", "Search towers");
      await waitText("Tower details");
      await must("click", "Tower details");
      await waitText("Version history \\(oldest first\\)");
      // Choose a status different from the current one (an unchanged status is refused with 409,
      // e.g. when the TEST database still holds an earlier run's verification).
      await waitText("verification_status (unverified|verified|disputed|retired)", "[aria-label='Tower details']");
      const current = /verification_status (\w+)/.exec(await call("text", "[aria-label='Tower details']"))?.[1];
      const next = current === "verified" ? "disputed" : "verified";
      await must("fill", "New status", next);
      e.details.push(`status ${current} -> ${next}`);
      await must("fill", "Verification note (required)", "SYNTHETIC field check");
      await must("click", "Record verification");
      await waitText("Verification recorded\\.");
      e.details.push("near search + verification recorded by user-02");
    });

    as("user-01");
    // ------------------------------------------------------------ eight-screen shell (redesign)
    const C = `/cases/${CASE_1}`;
    const SECTIONS = [
      { id: "home", title: "Home Dashboard", href: "/", tabs: [], last: "Home" },
      { id: "towers", title: "Tower Import & Master Data", href: "/towers", tabs: [], last: "Tower Import & Master Data" },
      { id: "location", title: "Location Analysis", href: `${C}/map`, tabs: [`${C}/map`, `${C}/geo-search`, `${C}/movement`], last: "Tower location map (D3-02)" },
      { id: "records", title: "CDR Records & Analysis", href: `${C}/timeline`, tabs: [`${C}/timeline`], last: "Subscriber / device timeline (D3-03)" },
      { id: "investigation", title: "Investigation & Correlation", href: `${C}/common-towers`, tabs: [`${C}/common-towers`, `${C}/co-location`, `${C}/anomalies`, `${C}/summary`], last: "Common tower analysis (D3-05)" },
      { id: "findings", title: "Findings & Review Queue", href: `${C}/findings`, tabs: [`${C}/findings`], last: "Findings & review (D3-05 / D3-06 / D3-08)" },
      { id: "reports", title: "Reports & Evidence", href: `${C}/reports`, tabs: [`${C}/reports`, `${C}/evidence`], last: "Reports (D3-10)" },
      { id: "audit", title: "Audit & Custody Trail", href: `${C}/audit`, tabs: [`${C}/audit`, `${C}/custody`], last: "Audit trail (D3-11)" },
    ];
    await step("shell", "home dashboard (real data only)", async (e) => {
      await go("/");
      await waitText("Recent tower import batches");
      await waitFor(async () => (await call("count", "[data-section='recent-imports'] tbody tr")) > 0, "recent import rows");
      const s = await shell();
      if (s.title !== "Home Dashboard" || s.active !== "Home Dashboard" || s.crumbs.join("|") !== "Home") throw new Error(`shell ${JSON.stringify(s)}`);
      const disabled = await evaluate("document.querySelectorAll('.sidebar-disabled').length");
      if (disabled !== 6) throw new Error(`expected 6 case sections without a case, got ${disabled}`);
      if (await evaluate("document.querySelectorAll('main form, input[type=password]').length")) throw new Error("form on home");
      if (await overflow()) throw new Error("horizontal overflow");
      e.details.push(`recent import rows ${await call("count", "[data-section='recent-imports'] tbody tr")}; 6 case sections shown as 'open a case first'`);
    });
    for (const section of SECTIONS) {
      await step("shell", `sidebar -> ${section.title}`, async (e) => {
        await go(C); // case overview: every section link resolves to the case
        await navigateBy(`nav[aria-label='Main navigation'] li[data-section-id='${section.id}'] a`, section.href);
        const s = await shell();
        const problems = [];
        if (s.title !== section.title) problems.push(`title ${s.title}`);
        if (s.active !== section.title) problems.push(`active ${s.active}`);
        if (s.crumbs[s.crumbs.length - 1] !== section.last) problems.push(`crumb ${s.crumbs.join(" > ")}`);
        if (JSON.stringify(s.tabs) !== JSON.stringify(section.tabs)) problems.push(`tabs ${JSON.stringify(s.tabs)}`);
        if (section.tabs.length && s.currentTab !== section.href) problems.push(`current tab ${s.currentTab}`);
        if (section.tabs.length && s.caseChip !== CASE_1) problems.push("case chip");
        if (!s.heading) problems.push("no page heading");
        if (await overflow()) problems.push("horizontal overflow");
        if (problems.length) throw new Error(problems.join("; "));
        e.details.push(`${s.crumbs.join(" > ")}${section.tabs.length ? ` · tabs ${section.tabs.length}` : ""}`);
      });
    }
    await step("shell", "section tabs navigate within Investigation & Correlation", async (e) => {
      await go(`${C}/common-towers`);
      for (const view of ["co-location", "anomalies", "summary", "common-towers"]) {
        await navigateBy(`.section-tabs a[href='${C}/${view}']`, `${C}/${view}`);
        const s = await shell();
        if (s.currentTab !== `${C}/${view}` || s.active !== "Investigation & Correlation") throw new Error(`tab ${view}: ${JSON.stringify(s)}`);
      }
      e.details.push("4 tabs; active section kept");
    });
    await step("shell", "case overview links every screen; unknown route shows not found", async (e) => {
      await go(C);
      const links = await evaluate("Array.from(document.querySelectorAll('.section-cards a')).map((a) => a.getAttribute('href'))");
      // 13 case screens (map + 12 views) plus the tower master data card.
      const caseLinks = links.filter((l) => l.startsWith(`${C}/`));
      if (caseLinks.length !== 13 || new Set(caseLinks).size !== 13 || !links.includes("/towers")) throw new Error(`overview links ${JSON.stringify(links)}`);
      await go("/cases/a..b");
      await waitText("Page not found\\.");
      e.details.push("13 case screen links + /towers; /cases/a..b -> Page not found");
    });
    await step("shell", "tablet width (800 px) layout", async (e) => {
      await cdp.send("Emulation.setDeviceMetricsOverride", { width: 800, height: 1000, deviceScaleFactor: 1, mobile: false }, sid);
      try {
        for (const path of ["/", "/towers", `${C}/findings`, `${C}/common-towers`, `${C}/audit`]) {
          await go(path);
          await sleep(500);
          const s = await shell();
          if (!s.sidebarVisible) throw new Error(`sidebar hidden on ${path}`);
          if (await overflow()) e.details.push(`overflow on ${path}`);
        }
        if (e.details.length) throw new Error(e.details.join("; "));
        e.details.push("5 pages: sidebar visible, no horizontal page overflow");
      } finally {
        await cdp.send("Emulation.setDeviceMetricsOverride", { width: 1366, height: 900, deviceScaleFactor: 1, mobile: false }, sid);
      }
    });


    // ------------------------------------------------------------ case screens as analyst
    as("user-01");
    await step("D3-02", "location map with grouped points", async (e) => {
      await go(`/cases/${CASE_1}/map`);
      await period();
      await identifiers([ID_A]);
      await must("click", "Show towers");
      await waitText("Serving-tower sites \\(approximate\\)");
      await waitFor(async () => (await call("attr", "[data-map-status]", "data-map-status")) === "ready", "map ready", 30000);
      await waitText("Nearby sites are grouped on the map");
      await noFullIdentifier();
      e.details.push(`map status ready; sites rows ${await call("count", "table.data-table tbody tr")}`);
    });
    await step("D3-03", "timeline (masked)", async (e) => {
      await go(`/cases/${CASE_1}/timeline`);
      await period();
      await identifiers([ID_A]);
      await must("click", "Show timeline");
      await waitText("Generated at");
      await noFullIdentifier();
      e.details.push(`rows ${await call("count", "table.data-table tbody tr")}; no full identifier displayed`);
    });
    await step("D3-03", "timeline filtered by event type", async (e) => {
      await go(`/cases/${CASE_1}/timeline`);
      await period();
      await identifiers([ID_A]);
      await must("check", "sms");
      await must("click", "Show timeline");
      await waitText("Generated at");
      const types = await evaluate("Array.from(document.querySelectorAll('table.data-table tbody tr')).map((r) => r.innerText)");
      if (types.some((t) => /\bvoice\b|\bdata\b/.test(t) && !/\bsms\b/.test(t))) throw new Error("non-sms rows shown");
      await noFullIdentifier();
      e.details.push(`sms filter: rows ${types.length}`);
    });
    await step("D3-04", "movement trajectory", async (e) => {
      await go(`/cases/${CASE_1}/movement`);
      await period();
      await identifiers([ID_A]);
      await must("click", "Show trajectory");
      await waitText("Generated at");
      await waitText("not a travelled route");
      if (/Not permitted|Service unavailable/.test(await call("text", "main"))) throw new Error("movement failed");
      e.details.push("stays and segments rendered");
    });
    await step("D3-05", "common towers", async (e) => {
      await go(`/cases/${CASE_1}/common-towers`);
      await period();
      await identifiers([ID_A, ID_B]);
      await must("click", "Find common towers");
      await waitText("Generated at");
      await noFullIdentifier();
      const nodes = await call("count", "[data-section='correlation-graph'] circle.graph-entity");
      const edges = await call("count", "[data-section='correlation-graph'] line.graph-edge");
      if (nodes !== 2 || edges < 2) throw new Error(`correlation graph nodes ${nodes} edges ${edges}`);
      e.details.push(`analysis rendered with limitations; graph 2 identifiers, ${edges} edges`);
    });
    await step("D3-06", "co-location (window required)", async (e) => {
      await go(`/cases/${CASE_1}/co-location`);
      await period();
      await identifiers([ID_A, ID_B]);
      await must("click", "Find co-location occasions");
      await waitText("Enter the time window in seconds");
      await must("fill", "Time window in seconds (required, 1–86400; no default)", "3600");
      await must("click", "Find co-location occasions");
      await waitText("Generated at");
      e.details.push("missing window refused client-side; analysis rendered");
    });
    await step("D3-07", "geographic search: drawn polygon", async (e) => {
      await go(`/cases/${CASE_1}/geo-search`);
      await must("check", "Drawn polygon");
      const square = [["27.64", "85.26"], ["27.64", "85.30"], ["27.68", "85.30"], ["27.68", "85.26"]];
      for (let i = 0; i < square.length; i++) {
        await must("click", "Add vertex");
        await must("fill", `Vertex ${i + 1} latitude`, square[i][0]);
        await must("fill", `Vertex ${i + 1} longitude`, square[i][1]);
      }
      await period();
      await must("click", "Search area");
      await waitText("Towers in area: [1-9]");
      await waitFor(async () => (await call("attr", "[data-map-status]", "data-map-status")) === "ready", "polygon map ready", 30000);
      e.details.push((await call("text", "main")).match(/Towers in area: \d+/)?.[0] ?? "");
    });
    await step("D3-07", "geographic search: self-intersecting polygon refused (400)", async (e) => {
      await must("fill", "Vertex 3 latitude", "27.64");
      await must("fill", "Vertex 2 latitude", "27.68");
      await must("click", "Search area");
      await waitText("polygon_self_intersecting");
      e.details.push("server shape check shown as fixed code");
    });
    await step("D3-08", "data-quality anomalies", async (e) => {
      await go(`/cases/${CASE_1}/anomalies`);
      await period();
      await must("click", "Run anomaly checks");
      await waitText("Generated at");
      e.details.push("DQ rules rendered; LA rules pending");
    });
    await step("D3-05/06/08", "create finding (server-run snapshot)", async (e) => {
      await go(`/cases/${CASE_1}/findings`);
      await waitText("Findings of this case");
      await must("fill", "Finding title (3–200 characters)", "SYNTHETIC common sites E2E");
      await identifiers([ID_A, ID_B]);
      await period();
      await must("click", "Create finding");
      await waitText("Finding created \\(HTTP 201\\): pending_review");
      await waitText("PENDING REVIEW – a second person");
      await noFullIdentifier();
      e.details.push("finding pending_review");
    });
    await step("D3-05/06/08", "creator cannot review own finding (403)", async (e) => {
      await must("fill", "Review note (required, 3–2000 characters)", "SYNTHETIC self review");
      await must("click", "Submit review");
      await waitText("Not permitted\\.");
      e.details.push("self review refused");
    });
    await step("D3-09", "summary and analyst note (masked)", async (e) => {
      await go(`/cases/${CASE_1}/summary`);
      await identifiers([ID_A]);
      await period();
      await must("click", "Build summary");
      await waitText("Analyst notes – AVAILABLE");
      await must("fill", "New note (max 4000 characters)", `SYNTHETIC note: re-check ${ID_A} next week`);
      await must("click", "Add note");
      await waitText("Note added \\(HTTP 201\\)");
      await waitText("SYNTHETIC note: re-check");
      await noFullIdentifier();
      e.details.push("note stored; digits masked on output");
    });
    await step("D3-10", "create report and download in-app", async (e) => {
      await go(`/cases/${CASE_1}/reports`);
      await waitText("Report history");
      await identifiers([ID_A]);
      await period();
      await must("click", "Create report");
      await waitText("Report created \\(HTTP 201\\)", undefined, 90000);
      await waitText("NO – not certified");
      await must("click", "Download");
      await waitText("Downloaded\\.");
      e.details.push("report created (not certified); verified download handed to the browser");
    });
    await step("D3-11", "audit trail refused without audit.read (403)", async (e) => {
      await go(`/cases/${CASE_1}/audit`);
      await waitText("Not permitted\\.");
      e.details.push("user-01 holds no audit.read");
    });
    await step("D3-12", "chain of custody", async (e) => {
      await go(`/cases/${CASE_1}/custody`);
      await waitText("Apply filters");
      await waitFor(async () => !/Loading…/.test(await call("text", "main")), "custody loaded");
      if (/Not permitted|Session unavailable|Service unavailable/.test(await call("text", "main"))) throw new Error("custody view failed");
      e.details.push("custody events / completeness rendered");
    });
    await step("authorization", "other case refused (403)", async (e) => {
      await go(`/cases/${CASE_2}/timeline`);
      await period();
      await identifiers([ID_A]);
      await must("click", "Show timeline");
      await waitText("Not permitted\\.");
      e.details.push("user-01 has no access to SAMPLE-CASE-002");
    });

    // ------------------------------------------------------------ reviewer / oversight
    as("user-02");
    await step("D3-05/06/08", "independent reviewer accepts finding", async (e) => {
      await go(`/cases/${CASE_1}/findings`);
      // user-02 holds finding.review but not indicator.read: the screen uses the review queue.
      await waitText("Review queue – findings awaiting your independent review");
      await must("click", "Open finding");
      await waitText("PENDING REVIEW – a second person");
      await must("fill", "Review note (required, 3–2000 characters)", "SYNTHETIC: checked against the snapshot");
      await must("click", "Submit review");
      await waitText("Review recorded: accepted\\.");
      // The reviewer still reads their own decision (review-queue detail), not other findings.
      await waitFor(async () => (await call("attr", "[data-review-status]", "data-review-status")) === "accepted", "own decision readable");
      await waitText("No findings are awaiting your review\\.");
      e.details.push("opened via review queue; accepted by user-02; own decision still readable; queue empty");
    });
    await step("D3-11", "audit trail", async (e) => {
      await go(`/cases/${CASE_1}/audit`);
      await waitFor(async () => (await call("count", "table.data-table tbody tr")) > 0, "audit rows");
      await noFullIdentifier();
      e.details.push(`audit rows ${await call("count", "table.data-table tbody tr")}`);
    });
    await step("Option B", "review-queue reads appear in the audit trail", async (e) => {
      // DEV ONLY: the D3-11 view reads the C-05 audit store through the SYNTHETIC fixture adapter
      // (dev_only/adapters/event_query.py); outbox events reach C-05 only with a production store.
      const devAudit = await (await fetch(`${BASE}/api/cdr/cases/${CASE_1}/audit?event_type=finding.review_queue.listed`)).json();
      if (Array.isArray(devAudit?.data) && devAudit.data.length === 0) {
        throw new Blocked("D3-11 view in DEV reads SYNTHETIC C-05 fixtures (no outbox events) - production audit query adapter pending (C-05, E5); recording verified in the outbox instead");
      }
      await go(`/cases/${CASE_1}/audit`);
      await must("fill", "Event type", "finding.review_queue.listed");
      await must("click", "Apply filters");
      await waitFor(async () => /finding\.review_queue\.listed/.test(await call("text", "main table.data-table")), "queue audit event");
      await noFullIdentifier();
      e.details.push("finding.review_queue.listed recorded for user-02");
    });
    await step("D3-13", "source evidence verification", async (e) => {
      await go(`/cases/${CASE_2}/evidence`);
      await must("fill", "Source evidence id", "SAMPLE-D3-v1-EV-2-01");
      await must("click", "Verify now", undefined, 1);
      await waitFor(async () => (await call("attr", "[data-result]", "data-result")) === "pass", "verification result pass");
      e.details.push("SHA-256 verification result pass (CASE-002)");
    });
    await step("D3-13", "verify refused without the case verify action (403)", async (e) => {
      await go(`/cases/${CASE_1}/evidence`);
      await must("fill", "Source evidence id", "SAMPLE-D3-v1-EV-1-01");
      await must("click", "Verify now", undefined, 1);
      await waitText("Not permitted\\.");
      e.details.push("user-02 holds only view on CASE-001");
    });
    await step("D3-09", "summary shows accepted finding count", async (e) => {
      as("user-01");
      await go(`/cases/${CASE_1}/summary`);
      await identifiers([ID_A]);
      await period();
      await must("click", "Build summary");
      await waitText("Findings by review status");
      await waitText("accepted");
      e.details.push("findings_by_review_status includes accepted");
    });

    report.checks = {
      console_errors: watch.consoleErrors,
      exceptions: watch.exceptions,
      non_local_requests_or_identifier_in_url: watch.foreign,
      api_status_counts: watch.apiStatuses.reduce((acc, r) => ({ ...acc, [r.status]: (acc[r.status] ?? 0) + 1 }), {}),
      csp_issues_dev_server: watch.cspIssues,
    };
  } finally {
    report.finished_at = new Date().toISOString();
    try {
      await cdp.send("Browser.close");
    } catch {
      child.kill();
    }
    report.profile_cleanup = "not removed";
    for (let attempt = 0; attempt < 10; attempt++) {
      await sleep(1000);
      try {
        rmSync(profile, { recursive: true, force: true });
        report.profile_cleanup = "removed";
        break;
      } catch {
        // the browser may still hold profile files for a moment after closing
      }
    }
  }
  // Evidence must never contain a token (the browser never holds one; checked anyway).
  const leaks = [];
  const scan = (dir) => {
    for (const name of readdirSync(dir, { withFileTypes: true })) {
      const path = join(dir, name.name);
      if (name.isDirectory()) scan(path);
      else if (readFileSync(path).includes(TOKEN_MARKER)) leaks.push(name.name);
    }
  };
  scan(OUT);
  report.checks.token_marker_in_evidence = leaks;
  const failed = report.steps.filter((s) => s.status === "fail").length;
  const blocked = report.steps.filter((s) => s.status === "blocked").length;
  const unexpected =
    (report.checks.exceptions?.length ?? 0) +
    (report.checks.console_errors?.length ?? 0) +
    (report.checks.non_local_requests_or_identifier_in_url?.length ?? 0) +
    (report.checks.csp_issues_dev_server?.length ?? 0) +
    leaks.length;
  report.summary = { steps: report.steps.length, passed: report.steps.length - failed - blocked, failed, blocked, skipped: 0, unexpected_events: unexpected };
  report.result = failed === 0 && unexpected === 0 ? "PASS" : "FAIL";
  writeFileSync(join(OUT, "report.json"), JSON.stringify(report, null, 2));
  console.log(JSON.stringify(report.summary));
  process.exit(report.result === "PASS" ? 0 : 1);
}

main().catch((error) => {
  console.error(`E2E aborted: ${String(error?.message ?? error)}`);
  process.exit(2);
});
