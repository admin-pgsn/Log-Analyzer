import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, onTestFinished, vi } from "vitest";

import { envelope, errorBody, expectIdentifiersOnlyInBody, fillIdentifiers, fillPeriod, IDENTIFIERS, mockApi } from "../../test/cdr-location/mockApi";
import { ReportsScreen } from "./ReportsScreen";

const REPORT_ID = "33333333-4444-4555-8666-777777777777";
const DISCLAIMER =
  "DEVELOPMENT REPORT - generated from SYNTHETIC/development data sources. Not an official or certified forensic report.";
const REPORT = {
  report_id: REPORT_ID,
  case_id: "SAMPLE-CASE-001",
  format: "pdf",
  status: "available",
  created_by: "analyst-1",
  created_at: "2026-11-08T09:00:00+00:00",
  content_sha256: "ab".repeat(32),
  size_bytes: 2048,
  certified: false,
  disclaimer: DISCLAIMER,
};
const LIST = /^\/api\/cdr\/cases\/SAMPLE-CASE-001\/reports$/;

afterEach(cleanup);

describe("ReportsScreen", () => {
  it("loads the history with a loading state and shows the not-certified disclaimer", async () => {
    const api = mockApi([{ match: LIST, method: "GET", pending: true }]);
    const { container } = render(<ReportsScreen caseId="SAMPLE-CASE-001" fetchImpl={api.fetchImpl} />);
    expect(await screen.findByText("Loading…")).toBeTruthy();
    expect(container.querySelector("[data-notice='not-certified']")?.textContent).toContain("NOT CERTIFIED");
  });

  it("renders the history and downloads in-app from the same-origin content path (N6)", async () => {
    const createObjectURL = vi.fn(() => "blob:local-2");
    Object.assign(URL, { createObjectURL, revokeObjectURL: vi.fn() });
    onTestFinished(() => {
      delete (URL as unknown as Record<string, unknown>).createObjectURL;
      delete (URL as unknown as Record<string, unknown>).revokeObjectURL;
    });
    const click = vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => undefined);
    const api = mockApi([
      { match: /\/content$/, method: "GET", raw: "%PDF-1.4" },
      { match: LIST, method: "GET", body: envelope([REPORT]) },
    ]);
    render(<ReportsScreen caseId="SAMPLE-CASE-001" fetchImpl={api.fetchImpl} />);
    expect(screen.queryByRole("link", { name: "Download" })).toBeNull();
    fireEvent.click(await screen.findByRole("button", { name: "Download" }));
    expect(await screen.findByText(/Downloaded\./)).toBeTruthy();
    const get = api.calls.find((c) => c.url.endsWith("/content"));
    expect(get?.url).toBe(`/api/cdr/cases/SAMPLE-CASE-001/reports/${REPORT_ID}/content`);
    expect(get?.method).toBe("GET");
    expect(Object.keys(get?.headers ?? {})).not.toContain("authorization");
    expect(createObjectURL).toHaveBeenCalledTimes(1);
    expect(click).toHaveBeenCalledTimes(1);
    expect(screen.getByText("Not certified")).toBeTruthy();
  });

  it.each([
    [401, /Session unavailable – platform session contract pending/],
    [403, /^Not permitted\.$/],
    [404, /Not found, or not accessible\./],
  ])("download %i shows the fixed message, never the raw error body", async (status, message) => {
    const api = mockApi([
      { match: /\/content$/, method: "GET", status, body: errorBody("DENIED") },
      { match: LIST, method: "GET", body: envelope([REPORT]) },
    ]);
    const { container } = render(<ReportsScreen caseId="SAMPLE-CASE-001" fetchImpl={api.fetchImpl} />);
    fireEvent.click(await screen.findByRole("button", { name: "Download" }));
    expect(await screen.findByText(message)).toBeTruthy();
    expect(container.textContent).not.toContain("Fixed server message.");
    expect(container.textContent).not.toContain("DENIED");
  });

  it("empty, 401 and 403 states", async () => {
    let api = mockApi([{ match: LIST, body: envelope([]) }]);
    render(<ReportsScreen caseId="SAMPLE-CASE-001" fetchImpl={api.fetchImpl} />);
    expect(await screen.findByText("No reports have been created for this case.")).toBeTruthy();
    cleanup();
    api = mockApi([{ match: LIST, status: 401, body: errorBody("UNAUTHENTICATED") }]);
    render(<ReportsScreen caseId="SAMPLE-CASE-001" fetchImpl={api.fetchImpl} />);
    expect(await screen.findByText(/Session unavailable – platform session contract pending/)).toBeTruthy();
    cleanup();
    api = mockApi([{ match: LIST, status: 403, body: errorBody("FORBIDDEN") }]);
    render(<ReportsScreen caseId="SAMPLE-CASE-001" fetchImpl={api.fetchImpl} />);
    expect(await screen.findByText("Not permitted.")).toBeTruthy();
  });

  it("creates a report: identifiers only in the POST body; shows certified no + disclaimer", async () => {
    const api = mockApi([
      { match: LIST, method: "POST", status: 201, body: envelope(REPORT, { disclaimer: DISCLAIMER }) },
      { match: LIST, method: "GET", body: envelope([]) },
    ]);
    render(<ReportsScreen caseId="SAMPLE-CASE-001" fetchImpl={api.fetchImpl} />);
    await screen.findByText("No reports have been created for this case.");
    fireEvent.change(screen.getByLabelText("Format"), { target: { value: "xlsx" } });
    fillIdentifiers([IDENTIFIERS[0], IDENTIFIERS[1]]);
    fillPeriod();
    fireEvent.change(screen.getByLabelText("Title (optional)"), { target: { value: "Weekly" } });
    fireEvent.click(screen.getByRole("button", { name: "Create report" }));
    expect(await screen.findByText(/Report created \(HTTP 201\)/)).toBeTruthy();
    expect(screen.getByText(DISCLAIMER)).toBeTruthy();
    const post = api.calls.find((c) => c.method === "POST");
    const body = JSON.parse(post?.body ?? "{}");
    expect(body.format).toBe("xlsx");
    expect(body.title).toBe("Weekly");
    expect(body.window_seconds).toBeUndefined();
    expectIdentifiersOnlyInBody(api.calls, [IDENTIFIERS[0], IDENTIFIERS[1]]);
    // History is reloaded after creation.
    await waitFor(() => expect(api.calls.filter((c) => c.method === "GET").length).toBe(2));
  });

  it("exports with a required justification and hands the file to the browser", async () => {
    const createObjectURL = vi.fn(() => "blob:local-1");
    const revokeObjectURL = vi.fn();
    // jsdom has no object URLs: provide them for this test only (removed in finally).
    Object.assign(URL, { createObjectURL, revokeObjectURL });
    onTestFinished(() => {
      delete (URL as unknown as Record<string, unknown>).createObjectURL;
      delete (URL as unknown as Record<string, unknown>).revokeObjectURL;
    });
    const click = vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => undefined);
    const api = mockApi([
      { match: /\/export$/, method: "POST", raw: "%PDF-1.7" },
      { match: LIST, method: "GET", body: envelope([REPORT]) },
    ]);
    render(<ReportsScreen caseId="SAMPLE-CASE-001" fetchImpl={api.fetchImpl} />);
    fireEvent.click(await screen.findByRole("button", { name: "Export with justification…" }));
    fireEvent.click(screen.getByRole("button", { name: "Export" }));
    expect(screen.getByText(/A justification \(at least 3 characters\) is required/)).toBeTruthy();
    fireEvent.change(screen.getByLabelText("Export justification (required)"), { target: { value: "Court request 12" } });
    fireEvent.click(screen.getByRole("button", { name: "Export" }));
    expect(await screen.findByText(/Export released/)).toBeTruthy();
    const post = api.calls.find((c) => c.method === "POST");
    expect(post?.url).toBe(`/api/cdr/cases/SAMPLE-CASE-001/reports/${REPORT_ID}/export`);
    expect(JSON.parse(post?.body ?? "{}")).toEqual({ format: "pdf", justification: "Court request 12" });
    expect(createObjectURL).toHaveBeenCalledTimes(1);
    expect(click).toHaveBeenCalledTimes(1);
  });

  it("export 403 shows not permitted", async () => {
    const api = mockApi([
      { match: /\/export$/, method: "POST", status: 403, body: errorBody("FORBIDDEN") },
      { match: LIST, method: "GET", body: envelope([REPORT]) },
    ]);
    render(<ReportsScreen caseId="SAMPLE-CASE-001" fetchImpl={api.fetchImpl} />);
    fireEvent.click(await screen.findByRole("button", { name: "Export with justification…" }));
    fireEvent.change(screen.getByLabelText("Export justification (required)"), { target: { value: "Reason" } });
    fireEvent.click(screen.getByRole("button", { name: "Export" }));
    expect(await screen.findByText("Not permitted.")).toBeTruthy();
  });
});

describe("ReportsScreen: integrity of each report", () => {
  const VERIFY = new RegExp(`^/api/cdr/evidence/${REPORT_ID}/verifications$`);
  const PASS = { result: "pass", expected_sha256: "ab".repeat(32), observed_sha256: "ab".repeat(32), verified_at: "2026-11-17T13:00:00+00:00" };

  it("shows the last integrity result of each report and verifies one on request", async () => {
    const api = mockApi([
      { match: LIST, method: "GET", body: envelope([REPORT]) },
      { match: VERIFY, method: "GET", body: envelope([]) },
      { match: VERIFY, method: "POST", status: 201, body: envelope(PASS) },
    ]);
    const { container } = render(<ReportsScreen caseId="SAMPLE-CASE-001" fetchImpl={api.fetchImpl} />);
    expect(await screen.findByText("Integrity")).toBeTruthy();
    await waitFor(() => expect(container.querySelector(".integrity-cell")?.textContent).toContain("Not verified yet"));
    fireEvent.click(screen.getByRole("button", { name: /Verify integrity of report 33333333/ }));
    await waitFor(() => expect(container.querySelector(".integrity-cell .result-chip")?.textContent).toBe("INTACT"));
    expect(api.calls.find((c) => c.method === "POST")?.url).toBe(`/api/cdr/evidence/${REPORT_ID}/verifications`);
  });

  it("a report that fails its check is marked FAILED in the history", async () => {
    const api = mockApi([
      { match: LIST, method: "GET", body: envelope([REPORT]) },
      { match: VERIFY, method: "GET", body: envelope([{ ...PASS, result: "fail", observed_sha256: "cd".repeat(32) }]) },
    ]);
    const { container } = render(<ReportsScreen caseId="SAMPLE-CASE-001" fetchImpl={api.fetchImpl} />);
    await waitFor(() => expect(container.querySelector(".integrity-cell .result-chip")?.textContent).toBe("FAILED"));
  });
});
