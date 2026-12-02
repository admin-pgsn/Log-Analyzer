import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, onTestFinished, vi } from "vitest";

import { envelope, mockApi } from "../../test/cdr-location/mockApi";
import { AuditScreen } from "./AuditScreen";
import { CustodyScreen } from "./CustodyScreen";
import { EvidenceScreen } from "./EvidenceScreen";
import { ReportsScreen } from "./ReportsScreen";
import { plainNotice } from "../../components/cdr-location/Notices";

afterEach(cleanup);

const base = { event_kind: "custody", source_module: "d3", actor: "a1", effective_identity: "a1", outcome: "allowed", correlation: {} };
const EVENTS = [
  { ...base, event_id: "e1", event_type: "file.received", occurred_at: "2026-11-08T09:00:00+00:00", target: { type: "file", id: "EV-1" }, details: { source_file: "cdr.csv", row_number: 7, evidence_id: "EV-1" } },
  { ...base, event_id: "e2", event_type: "evidence.verified", occurred_at: "2026-11-08T10:00:00+00:00", target: { type: "file", id: "EV-1" }, details: {} },
  { ...base, event_id: "e3", event_type: "report.exported", occurred_at: "2026-11-08T11:00:00+00:00", target: { type: "report", id: "R-1" }, details: {} },
];

describe("Audit / custody tabs, lifecycle and detail panel", () => {
  it("custody: lifecycle stages from returned events, selectable event detail with source row", async () => {
    const api = mockApi([{ match: /\/custody\?/, body: envelope(EVENTS, { completeness: { complete_page: true, missing_steps: [] } }, { limit: 100, next_cursor: null }) }]);
    const { container } = render(<CustodyScreen caseId="SAMPLE-CASE-001" fetchImpl={api.fetchImpl} />);
    await screen.findByText("File received");
    // the workspace bar already has the two tabs: no second pair inside the page
    expect(screen.queryByRole("navigation", { name: "Audit and custody tabs" })).toBeNull();
    const stage = (k: string) => container.querySelector(`[data-stage='${k}']`)?.getAttribute("data-recorded");
    expect([stage("imported"), stage("verified"), stage("analyzed"), stage("exported"), stage("released")]).toEqual(["true", "true", "false", "true", "false"]);
    expect(container.querySelector("[data-section='event-detail-empty']")).not.toBeNull();
    fireEvent.click(container.querySelector("tr[data-event-id='e1']") as Element);
    const detail = container.querySelector("[data-section='event-detail']");
    expect(detail?.textContent).toContain("cdr.csv");
    expect(detail?.textContent).toContain("7");
    expect(detail?.querySelector("a[href='/cases/SAMPLE-CASE-001/evidence']")).not.toBeNull();
    fireEvent.click(container.querySelector("tr[data-event-id='e2']") as Element);
    expect(container.querySelector("[data-section='event-detail']")?.textContent).toContain("no source file or row reference");
  });

  it("audit: no second tab pair, and an empty page shows no lifecycle", async () => {
    const api = mockApi([{ match: /\/audit\?/, body: envelope([], {}, { limit: 50, next_cursor: null }) }]);
    const { container } = render(<AuditScreen caseId="SAMPLE-CASE-001" fetchImpl={api.fetchImpl} />);
    await screen.findByText("No audit events match these filters.");
    expect(screen.queryByRole("link", { name: "Audit Events" })).toBeNull();
    expect(container.querySelector("[data-section='lifecycle']")).toBeNull();
  });
});

describe("Evidence hash comparison", () => {
  it("shows identical and different observed hashes from the API result of a report row", async () => {
    const REPORT_ID = "44444444-5555-4666-8777-888888888888";
    const row = { result: "fail", expected_sha256: "aa".repeat(32), observed_sha256: "bb".repeat(32) };
    const api = mockApi([
      { match: /\/cases\/SAMPLE-CASE-001\/reports$/, method: "GET", body: envelope([{ report_id: REPORT_ID, format: "pdf", created_at: "2026-11-17T12:00:00+00:00" }]) },
      { match: /\/custody/, method: "GET", body: envelope([]) },
      { match: /verifications$/, method: "POST", status: 201, body: envelope(row) },
      { match: /verifications$/, method: "GET", body: envelope([row, { ...row, result: "pass", observed_sha256: "aa".repeat(32) }]) },
    ]);
    const { container } = render(<EvidenceScreen caseId="SAMPLE-CASE-001" fetchImpl={api.fetchImpl} />);
    fireEvent.click(await screen.findByRole("button", { name: /^Details of Report/ }));
    await screen.findByText(/2 runs recorded: 1 pass · 1 fail · 0 unavailable\./);
    fireEvent.click(screen.getByRole("button", { name: /^Verify Report/ }));
    await screen.findByText("The two values differ.");
    expect(container.querySelector("[data-hash-match='different']")).not.toBeNull();
  });
});

describe("Reports live preview", () => {
  const ID = "33333333-4444-4555-8666-777777777777";
  const LIST = /\/reports$/;
  it("previews a stored PDF through the content API; xlsx is not previewed", async () => {
    Object.assign(URL, { createObjectURL: vi.fn(() => "blob:pv"), revokeObjectURL: vi.fn() });
    onTestFinished(() => {
      delete (URL as unknown as Record<string, unknown>).createObjectURL;
      delete (URL as unknown as Record<string, unknown>).revokeObjectURL;
    });
    const api = mockApi([
      { match: /\/content$/, raw: "%PDF-1.4" },
      { match: LIST, method: "GET", body: envelope([{ report_id: ID, format: "pdf", size_bytes: 10, content_sha256: "ab".repeat(32), certified: false }, { report_id: "33333333-4444-4555-8666-777777777778", format: "xlsx", certified: false }]) },
    ]);
    const { container } = render(<ReportsScreen caseId="SAMPLE-CASE-001" fetchImpl={api.fetchImpl} />);
    await screen.findAllByRole("button", { name: "Preview" });
    expect(container.querySelector(".report-preview")).toBeNull(); // no empty preview box before a report is chosen
    expect(api.calls.some((c) => c.url.endsWith("/content"))).toBe(false);
    fireEvent.click((await screen.findAllByRole("button", { name: "Preview" }))[0]);
    fireEvent.click(screen.getByRole("button", { name: "Preview report" }));
    await waitFor(() => expect(container.querySelector("iframe.report-frame")?.getAttribute("src")).toBe("blob:pv"));
    fireEvent.click(screen.getAllByRole("button", { name: "Preview" })[1]);
    fireEvent.click(screen.getByRole("button", { name: "Preview report" }));
    expect(await screen.findByText(/Preview is available for PDF reports only/)).toBeTruthy();
  });
});

describe("plainNotice", () => {
  it("removes contract / decision codes and review-state words, keeps the sentence", () => {
    expect(plainNotice("Read-only view of the shared audit store (C-05 PROPOSED).")).toBe("Read-only view of the shared audit store.");
    expect(plainNotice("Map data unavailable (DR-17).")).toBe("Map data unavailable.");
    expect(plainNotice("Nothing to remove here.")).toBe("Nothing to remove here.");
    expect(plainNotice("Thresholds pending (needs thresholds - DR-18 PENDING). No score is calculated.")).toBe("Thresholds pending. No score is calculated.");
    expect(plainNotice("Map data unavailable DR-17 PENDING.")).toBe("Map data unavailable.");
  });
});
