import { cleanup, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

vi.mock("maplibre-gl", () => ({
  Map: class {
    on() {
      return this;
    }
    remove() {}
  },
  setWorkerUrl: vi.fn(),
}));

import type { FetchLike } from "../../api/cdr-location/client";
import { productionSession } from "../../auth/cdr-location/session";
import { App } from "../../app/cdr-location/App";
import { envelope, errorBody, mockApi, type MockRoute } from "../../test/cdr-location/mockApi";
import { AuditScreen } from "./AuditScreen";
import { ReportsScreen } from "./ReportsScreen";

afterEach(cleanup);

/** mockApi plus the documented health header for SAMPLE data mode. */
function withSampleHealth(routes: MockRoute[], sample = true): FetchLike {
  const api = mockApi(routes);
  return async (url, init) => {
    if (url === "/api/cdr/d3/health") {
      return new Response("{}", { status: 200, headers: sample ? { "X-D3-Data-Mode": "SAMPLE-D3-v1" } : {} });
    }
    return api.fetchImpl(url, init);
  };
}

const IMPORTS: MockRoute = { match: /^\/api\/cdr\/towers\/imports\?/, method: "GET", body: envelope([]) };

describe("Home dashboard sample cases", () => {
  const recorded: string[] = [];
  function recording(fetchImpl: FetchLike): FetchLike {
    return async (url, init) => {
      recorded.push(url);
      return fetchImpl(url, init);
    };
  }
  afterEach(() => {
    recorded.length = 0;
  });

  it("an ordinary visit makes no protected request for the sample cases", async () => {
    const fetchImpl = recording(withSampleHealth([IMPORTS]));
    const { container } = render(<App session={productionSession} pathname="/" fetchImpl={fetchImpl} />);
    expect(await screen.findByText(/SYNTHETIC · development only/)).toBeTruthy();
    await screen.findByText("No import batches.");
    expect(recorded.some((u) => u.startsWith("/api/cdr/cases/"))).toBe(false);
    expect(container.querySelectorAll("[data-case-tile]").length).toBe(2);
    expect(container.querySelectorAll("form").length).toBe(0);
  });

  it("outside SAMPLE mode no sample cases are shown", async () => {
    const fetchImpl = withSampleHealth([IMPORTS], false);
    const { container } = render(<App session={productionSession} pathname="/" fetchImpl={fetchImpl} />);
    await screen.findByText("No import batches.");
    expect(container.querySelector("[data-section='sample-cases']")).toBeNull();
  });

  it("shows the hero, module tiles with icons and the sidebar icons", () => {
    const { container } = render(<App session={productionSession} pathname="/" fetchImpl={withSampleHealth([IMPORTS], false)} />);
    expect(container.querySelector("[data-section='hero']")).not.toBeNull();
    expect(container.querySelectorAll(".module-tile svg").length).toBe(6);
    expect(container.querySelectorAll("nav[aria-label='Main navigation'] svg").length).toBe(7);
  });
});

describe("Audit permission hint and tower-data hint", () => {
  it("a 403 on the audit trail explains the required permission", async () => {
    const api = mockApi([{ match: /\/audit/, method: "GET", status: 403, body: errorBody("FORBIDDEN") }]);
    const { container } = render(<AuditScreen caseId="SAMPLE-CASE-001" fetchImpl={api.fetchImpl} />);
    expect(await screen.findByText("Not permitted.")).toBeTruthy();
    const hint = container.querySelector("[data-hint='audit-permission']");
    expect(hint?.textContent).toContain("cdr.d3.audit.read");
    expect(hint?.textContent).toContain("user-01 does not hold it");
  });

  it("no hint for other audit outcomes", async () => {
    const api = mockApi([{ match: /\/audit/, method: "GET", status: 503, body: errorBody("UPSTREAM_UNAVAILABLE") }]);
    const { container } = render(<AuditScreen caseId="SAMPLE-CASE-001" fetchImpl={api.fetchImpl} />);
    expect(await screen.findByText("Service unavailable.")).toBeTruthy();
    expect(container.querySelector("[data-hint='audit-permission']")).toBeNull();
  });

  it.each(["map"])("the %s screen no longer shows the tower-import line (removed 2026-11-18) but keeps its approximate-location warning", async (view) => {
    const { container } = render(
      <App session={productionSession} pathname={`/cases/SAMPLE-CASE-001/${view}`} fetchImpl={withSampleHealth([], false)} />,
    );
    // the map screen loads on open; wait until the load has finished (the approximate-location warning is part of the map)
    const warning = view === "map" ? "approximate-location" : "serving-tower";
    await waitFor(() => expect(container.querySelector(`[data-notice='${warning}']`)).not.toBeNull());
    expect(container.querySelector("[data-notice='tower-data']")).toBeNull();
    expect(container.textContent).not.toContain("Start here: Import towers");
    expect(container.textContent).not.toContain("Open tower file");
  });
});

describe("Audit summary and store notice", () => {
  it("summarises the returned page and states that DEV reads the SYNTHETIC store", async () => {
    const events = [
      { event_id: "e1", event_kind: "audit", event_type: "analysis.run", actor: "u1", occurred_at: "t" },
      { event_id: "e2", event_kind: "custody", event_type: "report.created", actor: "u2", occurred_at: "t" },
    ];
    const api = mockApi([{ match: /\/audit/, method: "GET", body: envelope(events, {}, { limit: 50, next_cursor: null }) }]);
    const { container } = render(<AuditScreen caseId="SAMPLE-CASE-001" fetchImpl={api.fetchImpl} />);
    await waitFor(() => expect(container.querySelector("[data-section='event-summary']")).not.toBeNull());
    expect(container.querySelector("[data-section='event-summary']")?.textContent).toMatch(/2 events · 2 kinds · 2 actors/);
    expect(container.querySelector("[data-section='stats']")).toBeNull();
    // the development-store statement is kept, under "About this record"
    expect(container.querySelector("[data-section='about-record'] [data-notice='store-source']")?.textContent).toContain("synthetic development store");
  });
});

describe("Reports page sections", () => {
  it("has no jump tabs, no empty preview box and makes no finalised-summary call", async () => {
    const api = mockApi([{ match: /\/reports$/, method: "GET", body: envelope([]) }]);
    render(<ReportsScreen caseId="SAMPLE-CASE-001" fetchImpl={api.fetchImpl} />);
    await screen.findByText("No reports have been created for this case.");
    expect(screen.queryByRole("button", { name: "Report history" })).toBeNull(); // the page is short: no jump tabs
    expect(screen.queryByText("Live report preview")).toBeNull();
    expect(screen.queryByRole("button", { name: "Show finalised versions" })).toBeNull();
    expect(api.calls.some((c) => c.url.includes("/summary/finals"))).toBe(false);
  });
});
