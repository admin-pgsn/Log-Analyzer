import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";

import { envelope, errorBody, mockApi } from "../../test/cdr-location/mockApi";
import { AuditScreen } from "./AuditScreen";
import { CustodyScreen } from "./CustodyScreen";
import { safeDetails } from "./EventTable";

const EVENT = {
  event_id: "e-1",
  event_kind: "audit",
  event_type: "location.viewed",
  occurred_at: "2026-11-08T09:00:00+00:00",
  source_module: "d3",
  actor: "analyst-1",
  effective_identity: "analyst-1",
  via_service: null,
  case_id: "SAMPLE-CASE-001",
  target: { type: "case", id: "SAMPLE-CASE-001" },
  outcome: "allowed",
  correlation: { request_id: "req-1", decision_id: "dec-1", receipt_id: null },
  details: { view: "timeline", entity_count: 1, leaked: "9841000001" },
};

afterEach(cleanup);

describe("AuditScreen", () => {
  const AUDIT = /^\/api\/cdr\/cases\/SAMPLE-CASE-001\/audit\?/;

  it("loading, then read-only list with masked details", async () => {
    const pending = mockApi([{ match: AUDIT, pending: true }]);
    render(<AuditScreen caseId="SAMPLE-CASE-001" fetchImpl={pending.fetchImpl} />);
    expect(await screen.findByText("Loading…")).toBeTruthy();
    cleanup();
    const api = mockApi([{ match: AUDIT, body: envelope([EVENT], { notice: "Read-only view of the shared audit store (C-05 PROPOSED)." }, { limit: 50, next_cursor: null }) }]);
    const { container } = render(<AuditScreen caseId="SAMPLE-CASE-001" fetchImpl={api.fetchImpl} />);
    expect(await screen.findByText("Location viewed")).toBeTruthy();
    expect(container.textContent).toContain("Read-only view of the shared audit store");
    expect(container.textContent).not.toMatch(/C-05|PROPOSED/);
    expect(container.textContent).not.toContain("9841000001");
    expect(api.calls.every((c) => c.method === "GET")).toBe(true);
    expect(safeDetails({ a: "9841000001" })).toContain("[hidden]");
  });

  it("applies filters and pages with the cursor", async () => {
    const api = mockApi([{ match: AUDIT, body: envelope([EVENT], {}, { limit: 50, next_cursor: "A2" }) }]);
    render(<AuditScreen caseId="SAMPLE-CASE-001" fetchImpl={api.fetchImpl} />);
    await screen.findByText("Location viewed");
    fireEvent.change(screen.getByLabelText("Event type"), { target: { value: "report.exported" } });
    fireEvent.change(screen.getByLabelText("Target type"), { target: { value: "file" } });
    fireEvent.change(screen.getByLabelText("Target id"), { target: { value: "F-1" } });
    fireEvent.change(screen.getByLabelText("From"), { target: { value: "2026-11-01T00:00" } });
    fireEvent.click(screen.getByRole("button", { name: "Apply filters" }));
    await waitFor(() => expect(api.calls).toHaveLength(2));
    const params = new URL(api.calls[1].url, "http://x").searchParams;
    expect(params.get("event_type")).toBe("report.exported");
    expect(params.get("target_type")).toBe("file");
    expect(params.get("target_id")).toBe("F-1");
    expect(params.get("time_from")).toMatch(/^2026-11-01T00:00:00[+-]\d{2}:\d{2}$/);
    fireEvent.click(await screen.findByRole("button", { name: "Next page" }));
    await waitFor(() => expect(api.calls).toHaveLength(3));
    expect(api.calls[2].url).toContain("cursor=A2");
    expect(api.calls[2].url).toContain("event_type=report.exported");
  });

  it("invalid filters are refused client-side; empty, 401 and 403 states", async () => {
    let api = mockApi([{ match: AUDIT, body: envelope([], {}, { limit: 50, next_cursor: null }) }]);
    render(<AuditScreen caseId="SAMPLE-CASE-001" fetchImpl={api.fetchImpl} />);
    expect(await screen.findByText("No audit events match these filters.")).toBeTruthy();
    fireEvent.change(screen.getByLabelText("Target id"), { target: { value: "a/../b" } });
    fireEvent.click(screen.getByRole("button", { name: "Apply filters" }));
    expect(screen.getByText(/Target id: letters/)).toBeTruthy();
    expect(api.calls).toHaveLength(1);
    cleanup();
    api = mockApi([{ match: AUDIT, status: 401, body: errorBody("UNAUTHENTICATED") }]);
    render(<AuditScreen caseId="SAMPLE-CASE-001" fetchImpl={api.fetchImpl} />);
    expect(await screen.findByText(/Session unavailable – platform session contract pending/)).toBeTruthy();
    cleanup();
    api = mockApi([{ match: AUDIT, status: 403, body: errorBody("FORBIDDEN") }]);
    render(<AuditScreen caseId="SAMPLE-CASE-001" fetchImpl={api.fetchImpl} />);
    expect(await screen.findByText("Not permitted.")).toBeTruthy();
  });
});

describe("CustodyScreen", () => {
  const CUSTODY = /^\/api\/cdr\/cases\/SAMPLE-CASE-001\/custody\?/;
  const custodyEvent = { ...EVENT, event_kind: "custody", event_type: "file.received", details: {} };

  it("shows MISSING steps and an incomplete page prominently", async () => {
    const pending = mockApi([{ match: CUSTODY, pending: true }]);
    render(<CustodyScreen caseId="SAMPLE-CASE-001" fetchImpl={pending.fetchImpl} />);
    expect(await screen.findByText("Loading…")).toBeTruthy();
    cleanup();
    const api = mockApi([
      {
        match: CUSTODY,
        body: envelope(
          [custodyEvent],
          {
            completeness: {
              complete_page: false,
              missing_steps: ["file.scanned", "file.released"],
              notice: "Only events recorded in the custody store are shown; none are reconstructed.",
            },
          },
          { limit: 100, next_cursor: "C2" },
        ),
      },
    ]);
    const { container } = render(<CustodyScreen caseId="SAMPLE-CASE-001" fetchImpl={api.fetchImpl} />);
    expect(await screen.findByText("File received")).toBeTruthy();
    const panel = container.querySelector("[data-section='completeness']");
    expect(panel?.className).toContain("completeness-warning");
    expect(panel?.textContent).toContain("INCOMPLETE PAGE");
    expect(panel?.textContent).toContain("MISSING steps");
    expect(panel?.textContent).toContain("file.scanned");
    // Completeness is shown before the event list.
    const table = container.querySelector("table");
    expect(panel && table && panel.compareDocumentPosition(table) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  });

  it("filters by evidence reference; complete chain; empty, 401, 403", async () => {
    let api = mockApi([
      { match: CUSTODY, body: envelope([custodyEvent], { completeness: { complete_page: true, missing_steps: [], notice: "" } }, { limit: 100, next_cursor: null }) },
    ]);
    const { container } = render(<CustodyScreen caseId="SAMPLE-CASE-001" fetchImpl={api.fetchImpl} />);
    await screen.findByText("File received");
    expect(container.querySelector("[data-complete-page='true']")).not.toBeNull();
    fireEvent.change(screen.getByLabelText("Evidence reference"), { target: { value: "EV-9" } });
    fireEvent.click(screen.getByRole("button", { name: "Apply filters" }));
    const custodyCalls = () => api.calls.filter((c) => /\/custody/.test(c.url));  // the screen also reads the audit trail
    await waitFor(() => expect(custodyCalls()).toHaveLength(2));
    expect(custodyCalls()[1].url).toContain("evidence_ref=EV-9");
    cleanup();
    api = mockApi([{ match: CUSTODY, body: envelope([], { completeness: { complete_page: true, missing_steps: [] } }, { limit: 100, next_cursor: null }) }]);
    render(<CustodyScreen caseId="SAMPLE-CASE-001" fetchImpl={api.fetchImpl} />);
    expect(await screen.findByText("No custody events recorded for these filters.")).toBeTruthy();
    cleanup();
    api = mockApi([{ match: CUSTODY, status: 401, body: errorBody("UNAUTHENTICATED") }]);
    render(<CustodyScreen caseId="SAMPLE-CASE-001" fetchImpl={api.fetchImpl} />);
    expect(await screen.findByText(/Session unavailable – platform session contract pending/)).toBeTruthy();
    cleanup();
    api = mockApi([{ match: CUSTODY, status: 403, body: errorBody("FORBIDDEN") }]);
    render(<CustodyScreen caseId="SAMPLE-CASE-001" fetchImpl={api.fetchImpl} />);
    expect(await screen.findByText("Not permitted.")).toBeTruthy();
  });
});

describe("CustodyScreen: analysis and export actions from the audit trail", () => {
  const AUDIT = /^\/api\/cdr\/cases\/SAMPLE-CASE-001\/audit\?/;
  const CUSTODY = /^\/api\/cdr\/cases\/SAMPLE-CASE-001\/custody\?/;
  const custodyEvent = { ...EVENT, event_kind: "custody", event_type: "file.received", details: {} };
  const analysisEvent = (id: string, type: string, actor = "analyst-1") => ({
    event_id: id, event_kind: "audit", event_type: type, occurred_at: "2026-11-17T09:00:00+00:00", source_module: "d2", actor,
    effective_identity: actor, target: { type: "case", id: "SAMPLE-CASE-001" }, outcome: "success",
    correlation: { request_id: null, decision_id: null, receipt_id: null }, details: {},
  });

  it("lists analysis and export actions next to the custody events and marks the lifecycle stages", async () => {
    const api = mockApi([
      { match: CUSTODY, body: envelope([custodyEvent], { completeness: { complete_page: true, missing_steps: [], notice: "" } }, { limit: 100, next_cursor: null }) },
      { match: AUDIT, body: envelope([analysisEvent("A1", "analytics.frequency"), analysisEvent("A2", "report.export"), analysisEvent("A3", "security.access_denied")], {}, { limit: 200, next_cursor: null }) },
    ]);
    const { container } = render(<CustodyScreen caseId="SAMPLE-CASE-001" fetchImpl={api.fetchImpl} />);
    const panel = await waitFor(() => {
      const el = container.querySelector("[data-section='analysis-actions']");
      expect(el).not.toBeNull();
      return el as Element;
    });
    expect(panel.textContent).toContain("Analytics: frequency");
    expect(panel.textContent).toContain("Report export");
    expect(panel.textContent).not.toContain("security.access_denied");  // only analysis and export actions are listed
    expect(container.querySelector("[data-stage='analyzed']")?.getAttribute("data-recorded")).toBe("true");
    expect(container.querySelector("[data-stage='exported']")?.getAttribute("data-recorded")).toBe("true");
    expect(api.calls.every((c) => c.method === "GET")).toBe(true);
  });

  it("says so when no analysis action is recorded and keeps the custody chain readable", async () => {
    const api = mockApi([
      { match: CUSTODY, body: envelope([custodyEvent], { completeness: { complete_page: true, missing_steps: [], notice: "" } }, { limit: 100, next_cursor: null }) },
      { match: AUDIT, body: envelope([], {}, { limit: 200, next_cursor: null }) },
    ]);
    render(<CustodyScreen caseId="SAMPLE-CASE-001" fetchImpl={api.fetchImpl} />);
    expect(await screen.findByText("File received")).toBeTruthy();
    expect(await screen.findByText(/No analysis or export action is recorded/)).toBeTruthy();
  });

  it("still shows the custody chain when the audit trail cannot be read", async () => {
    const api = mockApi([
      { match: CUSTODY, body: envelope([custodyEvent], { completeness: { complete_page: true, missing_steps: [], notice: "" } }, { limit: 100, next_cursor: null }) },
      { match: AUDIT, status: 403, body: errorBody("FORBIDDEN") },
    ]);
    const { container } = render(<CustodyScreen caseId="SAMPLE-CASE-001" fetchImpl={api.fetchImpl} />);
    expect(await screen.findByText("File received")).toBeTruthy();
    expect(container.querySelector("[data-section='analysis-actions']")).toBeNull();
  });
});
