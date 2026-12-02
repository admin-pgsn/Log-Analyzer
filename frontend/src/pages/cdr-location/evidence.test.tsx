import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";

import { asEnvelope, d1History, d1Result } from "../../components/cdr-location/integrity";
import { envelope, errorBody, mockApi } from "../../test/cdr-location/mockApi";
import { EvidenceScreen, reportItems, sourceItems, summarise } from "./EvidenceScreen";

const REPORT_ID = "11111111-2222-4333-8444-555555555555";
const SOURCE_ID = "aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee";
const PASS = {
  verification_id: "v-1",
  verified_by: "analyst-1",
  evidence_kind: "d3_report",
  result: "pass",
  reason: null,
  expected_sha256: "aa".repeat(32),
  observed_sha256: "aa".repeat(32),
  size_bytes: 2048,
  method: "d3_file_store_verified_read",
};
const FAIL = { ...PASS, verification_id: "v-2", result: "fail", reason: "integrity_check_failed", observed_sha256: "bb".repeat(32) };

const REPORTS = envelope([{ report_id: REPORT_ID, format: "pdf", created_at: "2026-11-17T12:10:38+00:00", size_bytes: 340162, content_sha256: "cc".repeat(32) }]);
const CUSTODY = envelope([
  { event_type: "intake.received", occurred_at: "2026-11-11T09:25:12+00:00", target: { type: "source_file", id: SOURCE_ID }, details: { file_format: "csv" } },
  { event_type: "intake.stored", occurred_at: "2026-11-11T09:25:13+00:00", target: { type: "source_file", id: SOURCE_ID }, details: {} },
  { event_type: "report.created", occurred_at: "2026-11-17T12:10:38+00:00", target: { type: "report", id: REPORT_ID }, details: {} },
]);
const LIST_ROUTES = [
  { match: /\/cases\/SAMPLE-CASE-001\/reports$/, method: "GET" as const, body: REPORTS },
  { match: /\/cases\/SAMPLE-CASE-001\/custody/, method: "GET" as const, body: CUSTODY },
];
// D3 verifies its reports; the import module (D1, plain JSON replies) verifies the imported files.
const REPORT_PATH = new RegExp(`^/api/cdr/evidence/${REPORT_ID}/verifications$`);
const D1_HISTORY = new RegExp(`^/api/source-files/${SOURCE_ID}/custody-events$`);
const D1_VERIFY = new RegExp(`^/api/source-files/${SOURCE_ID}/verify-integrity$`);
const intactEvent = { sequence_number: 5, event_type: "integrity_verified", occurred_at: "2026-11-17T14:11:37+00:00", actor_id: "cdr-import-service", sha256_observed: "dd".repeat(32), details: { algorithm: "sha256" } };
const d1Log = (events: unknown[]) => ({ source_file_id: SOURCE_ID, chain_valid: true, events });
const ALL_INTACT = [
  ...LIST_ROUTES,
  { match: REPORT_PATH, method: "GET" as const, body: envelope([{ ...PASS, verified_at: "2026-11-17T13:00:00+00:00" }]) },
  { match: D1_HISTORY, method: "GET" as const, body: d1Log([intactEvent]) },
];

afterEach(cleanup);

const summary = () => screen.findByRole("status", { name: "Evidence integrity" });

describe("EvidenceScreen: one summary of the case", () => {
  it("says the evidence is intact when every report and imported file passed, and keeps the list closed", async () => {
    const api = mockApi(ALL_INTACT);
    const { container } = render(<EvidenceScreen caseId="SAMPLE-CASE-001" fetchImpl={api.fetchImpl} />);
    await waitFor(() => expect(container.querySelector("[data-level='ok']")).not.toBeNull());
    expect((await summary()).textContent).toContain("All 2 items of this case are intact");
    expect((container.querySelector("details.evidence-all") as HTMLDetailsElement).open).toBe(false);
    expect((await summary()).textContent).toContain("oldest: 2026-11-17 13:00 UTC");  // the older of the two recorded checks (report 13:00, imported file 14:11)
    expect(screen.getByText("Show all 2 items")).toBeTruthy();
  });

  it("says items are not verified yet (never a green message for unchecked files)", async () => {
    const api = mockApi([...LIST_ROUTES, { match: REPORT_PATH, method: "GET", body: envelope([]) }, { match: D1_HISTORY, method: "GET", body: d1Log([]) }]);
    const { container } = render(<EvidenceScreen caseId="SAMPLE-CASE-001" fetchImpl={api.fetchImpl} />);
    await waitFor(() => expect(container.querySelector("[data-level='never']")).not.toBeNull());
    expect((await summary()).textContent).toContain("2 items not verified yet");
    expect(container.querySelector("[data-level='ok']")).toBeNull();
  });

  it("a failed item turns the summary red, explains it and opens the list", async () => {
    const api = mockApi([
      ...LIST_ROUTES,
      { match: REPORT_PATH, method: "GET", body: envelope([{ ...FAIL, verified_at: "2026-11-17T13:00:00+00:00" }]) },
      { match: D1_HISTORY, method: "GET", body: d1Log([intactEvent]) },
    ]);
    const { container } = render(<EvidenceScreen caseId="SAMPLE-CASE-001" fetchImpl={api.fetchImpl} />);
    await waitFor(() => expect(container.querySelector("[data-level='fail']")).not.toBeNull());
    expect((await summary()).textContent).toContain("1 item failed the integrity check");
    expect((await summary()).textContent).toContain("Report this to your supervisor");
    expect((container.querySelector("details.evidence-all") as HTMLDetailsElement).open).toBe(true);
    expect(container.querySelector("tr[data-evidence='report'] .result-chip[data-result='fail']")?.textContent).toBe("FAILED");
  });

  it("an unreadable item is reported as not checked, not as intact", async () => {
    const api = mockApi([
      ...LIST_ROUTES,
      { match: REPORT_PATH, method: "GET", body: envelope([{ ...PASS, result: "unavailable", reason: "x" }]) },
      { match: D1_HISTORY, method: "GET", body: d1Log([intactEvent]) },
    ]);
    const { container } = render(<EvidenceScreen caseId="SAMPLE-CASE-001" fetchImpl={api.fetchImpl} />);
    await waitFor(() => expect(container.querySelector("[data-level='unavailable']")).not.toBeNull());
    expect((await summary()).textContent).toContain("1 item could not be checked");
  });

  it("verifies one report (D3 path) and updates its chip and the summary", async () => {
    const api = mockApi([
      ...LIST_ROUTES,
      { match: REPORT_PATH, method: "POST", status: 201, body: envelope(PASS) },
      { match: REPORT_PATH, method: "GET", body: envelope([]) },
      { match: D1_HISTORY, method: "GET", body: d1Log([intactEvent]) },
    ]);
    const { container } = render(<EvidenceScreen caseId="SAMPLE-CASE-001" fetchImpl={api.fetchImpl} />);
    fireEvent.click(await screen.findByRole("button", { name: /^Verify Report \(PDF\)/ }));
    expect(await screen.findByText(/PASS – the observed SHA-256 matches/)).toBeTruthy();
    expect(api.calls.find((c) => c.method === "POST")).toMatchObject({ url: `/api/cdr/evidence/${REPORT_ID}/verifications` });
    const result = container.querySelector(".verification[data-result='pass']") as HTMLElement;
    expect((result.textContent ?? "").split("aa".repeat(32)).length - 1).toBe(2);  // expected + observed, listed once
    await waitFor(() => expect(container.querySelector("tr[data-evidence='report'] .result-chip")?.textContent).toBe("INTACT"));
  });

  it("an imported file is verified by the import module (D1 path, plain JSON reply) and a mismatch is shown as FAIL", async () => {
    const api = mockApi([
      ...LIST_ROUTES,
      { match: D1_VERIFY, method: "POST", status: 200, body: { source_file_id: SOURCE_ID, intact: false, expected_sha256: "aa".repeat(32), observed_sha256: "bb".repeat(32), verified_at: "2026-11-17T15:00:00Z", custody_sequence_number: 7 } },
      { match: D1_HISTORY, method: "GET", body: d1Log([]) },
      { match: REPORT_PATH, method: "GET", body: envelope([]) },
    ]);
    const { container } = render(<EvidenceScreen caseId="SAMPLE-CASE-001" fetchImpl={api.fetchImpl} />);
    fireEvent.click(await screen.findByRole("button", { name: /^Verify Imported file/ }));
    expect(await screen.findByText(/FAIL – the observed SHA-256 does NOT match/)).toBeTruthy();
    expect(api.calls.find((c) => c.method === "POST")?.url).toBe(`/api/source-files/${SOURCE_ID}/verify-integrity`);
    expect(container.querySelector(".verification[data-result='fail']")?.textContent).toContain("bb".repeat(32));
    expect(api.calls.some((c) => c.url.includes("/source-evidence/") && c.url.includes(SOURCE_ID))).toBe(false);  // never through the D3 C-04 path
  });

  it("Verify all verifies every item, keeps the rows collapsed and ends with the right summary", async () => {
    const api = mockApi([
      ...LIST_ROUTES,
      { match: REPORT_PATH, method: "POST", status: 201, body: envelope(PASS) },
      { match: D1_VERIFY, method: "POST", body: { intact: true, expected_sha256: "dd".repeat(32), observed_sha256: "dd".repeat(32), verified_at: "2026-11-17T15:00:00Z" } },
      { match: REPORT_PATH, method: "GET", body: envelope([]) },
      { match: D1_HISTORY, method: "GET", body: d1Log([]) },
    ]);
    const { container } = render(<EvidenceScreen caseId="SAMPLE-CASE-001" fetchImpl={api.fetchImpl} />);
    await screen.findByText("Imported file (CSV)");
    fireEvent.click(await screen.findByRole("button", { name: "Verify all" }));
    await waitFor(() => expect(container.querySelector("[data-level='ok']")).not.toBeNull());
    expect((await summary()).textContent).toContain("All 2 items of this case are intact");
    expect(api.calls.filter((c) => c.method === "POST")).toHaveLength(2);
    expect(container.querySelector(".evidence-detail")).toBeNull();
  });

  it("says so when the case has no evidence, and when the lists cannot be read (the by-ID fallback stays)", async () => {
    let api = mockApi([
      { match: /\/reports$/, method: "GET", body: envelope([]) },
      { match: /\/custody/, method: "GET", body: envelope([]) },
    ]);
    render(<EvidenceScreen caseId="SAMPLE-CASE-001" fetchImpl={api.fetchImpl} />);
    expect(await screen.findByText(/No evidence is recorded for this case yet/)).toBeTruthy();
    cleanup();

    api = mockApi([
      { match: /\/reports$/, method: "GET", status: 403, body: errorBody("FORBIDDEN") },
      { match: /\/custody/, method: "GET", status: 403, body: errorBody("FORBIDDEN") },
    ]);
    render(<EvidenceScreen caseId="SAMPLE-CASE-001" fetchImpl={api.fetchImpl} />);
    expect((await screen.findAllByText(/^Not permitted\.$/)).length).toBeGreaterThan(0);
    expect(screen.queryByText("Verify by ID")).toBeNull();  // the by-ID section was removed (2026-11-17)
    expect(screen.queryByText(/No evidence is recorded for this case yet/)).toBeNull();
    expect(screen.queryByRole("status", { name: "Evidence integrity" })).toBeNull();
  });

  it("explains integrity in plain words and has no extra row of links", async () => {
    const api = mockApi(ALL_INTACT);
    const { container } = render(<EvidenceScreen caseId="SAMPLE-CASE-001" fetchImpl={api.fetchImpl} />);
    await screen.findByText("Imported file (CSV)");
    const text = container.textContent ?? "";
    expect(text).toContain("compares its SHA-256 fingerprint");
    expect(text).toContain("Intact means the file is identical to the original");
    expect(text).not.toMatch(/D3 file|variant is pending/);
    expect(container.querySelector(".jump-tabs")).toBeNull();
    expect(screen.queryByRole("link", { name: "Chain of Custody" })).toBeNull();
  });
});

describe("EvidenceScreen: no verify-by-ID section", () => {
  it("has no ID boxes: every item is verified from its row", async () => {
    const api = mockApi(ALL_INTACT);
    const { container } = render(<EvidenceScreen caseId="SAMPLE-CASE-001" fetchImpl={api.fetchImpl} />);
    await screen.findByText("Imported file (CSV)");
    expect(container.querySelector("details.advanced")).toBeNull();
    expect(container.querySelector("input[type='text']")).toBeNull();
    expect(screen.queryByText(/Verify (a report|an imported file) by ID/)).toBeNull();
  });
});

describe("summarise", () => {
  it("ranks failed above not readable above not verified above intact", () => {
    expect(summarise([]).level).toBe("empty");
    expect(summarise(["loading", "pass"]).level).toBe("loading");
    expect(summarise(["pass", "pass"]).level).toBe("ok");
    expect(summarise(["pass", "never"]).level).toBe("never");
    expect(summarise(["pass", "never", "unavailable"]).level).toBe("unavailable");
    expect(summarise(["error", "pass"]).level).toBe("unavailable");
    expect(summarise(["fail", "unavailable", "never", "pass"]).level).toBe("fail");
    expect(summarise(["pass"]).title).toBe("The evidence of this case is intact");
    // the banner says how old the information is
    expect(summarise(["pass", "pass"], "2026-11-17T15:26:00+00:00").detail).toContain("Based on the last check of each item (oldest: 2026-11-17 15:26 UTC). Select Verify all to re-check now.");
    expect(summarise(["fail", "pass"], "2026-11-17T15:26:00+00:00").detail).toContain("oldest: 2026-11-17 15:26 UTC");
    expect(summarise(["pass"], null).detail).not.toContain("Based on the last check");
    expect(summarise(["fail", "pass", "never"]).detail).toContain("1 intact · 1 failed · 0 could not be checked · 1 not verified yet");
  });
});

describe("integrity helpers (D1 adapter)", () => {
  it("reads D1 custody events as integrity history: verified = pass, failed = fail, other events ignored", () => {
    const history = d1History({
      events: [
        { event_type: "received", occurred_at: "2026-11-17T14:00:00Z" },
        { sequence_number: 5, event_type: "integrity_verified", occurred_at: "2026-11-17T14:11:37Z", actor_id: "cdr-import-service", sha256_observed: "dd".repeat(32), details: {} },
        { sequence_number: 7, event_type: "integrity_failed", occurred_at: "2026-11-17T15:00:00Z", sha256_observed: "ee".repeat(32), details: { expected_sha256: "dd".repeat(32), requested_by: "alice" } },
      ],
    });
    expect(history.map((h) => [h.result, h.verified_by])).toEqual([["pass", "cdr-import-service"], ["fail", "alice"]]);
    expect(history[0]).toMatchObject({ expected_sha256: "dd".repeat(32), observed_sha256: "dd".repeat(32), method: "d1_rehash" });
    expect(d1History(null)).toEqual([]);
  });

  it("maps the D1 check result", () => {
    expect(d1Result({ intact: true, expected_sha256: "a", observed_sha256: "a", verified_at: "t", custody_sequence_number: 3 })).toMatchObject({ result: "pass", verification_id: "custody #3" });
    expect(d1Result({ intact: false, expected_sha256: "a", observed_sha256: "b" })).toMatchObject({ result: "fail", reason: "hash_mismatch" });
  });

  it("wraps plain JSON into the envelope the D3 client expects, keeps errors as they are and keeps one identity per fetch", async () => {
    const base = async (_url: string, init: RequestInit) =>
      new Response(init.method === "POST" ? "{}" : JSON.stringify({ a: 1 }), { status: init.method === "POST" ? 404 : 200 });
    const wrapped = asEnvelope(base);
    expect(asEnvelope(base)).toBe(wrapped);
    expect(await (await wrapped("/api/x", { method: "GET" })).json()).toEqual({ data: { a: 1 } });
    expect((await wrapped("/api/x", { method: "POST" })).status).toBe(404);
  });
});

describe("evidence item helpers", () => {
  it("groups custody events by source file, ignores other targets, newest file first", () => {
    const items = sourceItems([
      { event_type: "intake.received", occurred_at: "2026-11-11T09:00:00+00:00", target: { type: "source_file", id: "file-a" }, details: { file_format: "csv" } },
      { event_type: "intake.stored", occurred_at: "2026-11-11T09:00:05+00:00", target: { type: "source_file", id: "file-a" } },
      { event_type: "intake.received", occurred_at: "2026-11-12T09:00:00+00:00", target: { type: "source_file", id: "file-b" }, details: { file_format: "xlsx" } },
      { event_type: "report.created", occurred_at: "2026-11-13T09:00:00+00:00", target: { type: "report", id: "r-1" } },
      { event_type: "x", occurred_at: "2026-11-13T09:00:00+00:00", target: { type: "source_file", id: "../bad" } },
    ]);
    expect(items.map((i) => [i.id, i.title])).toEqual([["file-b", "Imported file (XLSX)"], ["file-a", "Imported file (CSV)"]]);
    expect(items[0]).toMatchObject({ kind: "source", detail: "received 2026-11-12 09:00 UTC" });
  });

  it("lists only reports with a valid id", () => {
    const items = reportItems([{ report_id: REPORT_ID, format: "xlsx", created_at: "2026-11-17T12:10:00+00:00", size_bytes: 27075 }, { report_id: "not-a-uuid" }]);
    expect(items).toHaveLength(1);
    expect(items[0]).toMatchObject({ kind: "report", title: "Report (XLSX)" });
  });
});
