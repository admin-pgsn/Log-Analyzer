import { cleanup, render, screen } from "@testing-library/react";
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
import { App } from "./App";
import { CASE_VIEWS, CASE_VIEW_TITLES, casePath, parseRoute } from "./routes";

afterEach(cleanup);

const offline: FetchLike = async () => {
  throw new TypeError("offline");
};

describe("Phase 1 routes", () => {
  it.each(CASE_VIEWS)("/cases/SAMPLE-CASE-001/%s", (view) => {
    expect(parseRoute(`/cases/SAMPLE-CASE-001/${view}`)).toEqual({ kind: "case-view", caseId: "SAMPLE-CASE-001", view });
    expect(casePath("SAMPLE-CASE-001", view)).toBe(`/cases/SAMPLE-CASE-001/${view}`);
  });

  it("parses /towers and still rejects unknown views", () => {
    expect(parseRoute("/towers")).toEqual({ kind: "towers" });
    expect(parseRoute("/towers/")).toEqual({ kind: "towers" });
    expect(parseRoute("/towers/x")).toEqual({ kind: "not-found" });
    expect(parseRoute("/cases/SAMPLE-CASE-001/report")).toEqual({ kind: "not-found" });
    expect(parseRoute("/cases/SAMPLE-CASE-001/timeline/9841000001")).toEqual({ kind: "not-found" });
  });
});

describe("App with Phase 1 screens", () => {
  it.each(CASE_VIEWS)("renders the %s screen with case navigation", (view) => {
    const { container } = render(
      <App session={productionSession} pathname={`/cases/SAMPLE-CASE-001/${view}`} fetchImpl={offline} />,
    );
    // the geographic search has its own plain heading (the case is already in the page header)
    const plain: Record<string, string> = { "geo-search": "Geographic search", timeline: "Timeline", "co-location": "Co-location", anomalies: "Location anomalies", audit: "Audit trail", custody: "Chain of custody", reports: "Reports" };
    const heading = plain[view] ?? `${CASE_VIEW_TITLES[view]} – case SAMPLE-CASE-001`;
    expect(screen.getByRole("heading", { level: 2, name: heading })).toBeTruthy();
    expect(container.querySelector(`[data-screen='${view}']`)).not.toBeNull();
    const current = container.querySelector(".case-nav a[aria-current='page']");
    expect(current?.getAttribute("href")).toBe(`/cases/SAMPLE-CASE-001/${view}`);
    // The production session stays unavailable; the shell renders no login control.
    expect(screen.getByText(/Session unavailable/)).toBeTruthy();
    expect(container.querySelectorAll("input[type='password']").length).toBe(0);
  });

  it("renders the map screen and the towers screen", async () => {
    let view = render(<App session={productionSession} pathname="/cases/SAMPLE-CASE-001/map" fetchImpl={offline} />);
    expect(view.container.querySelector("[data-screen='map'] .map-shell")).not.toBeNull();
    expect(view.container.querySelector("[data-notice='map-data-unavailable']")).not.toBeNull();
    cleanup();
    view = render(<App session={productionSession} pathname="/towers" fetchImpl={offline} />);
    expect(screen.getByText("Tower master data")).toBeTruthy();
    // Offline: both loads fail with the fixed network message (no fabricated data).
    expect((await screen.findAllByText(/Network error/)).length).toBeGreaterThanOrEqual(2);
  });

  it("the overview links every screen and links reports (server decides)", () => {
    const { container } = render(<App session={productionSession} pathname="/cases/SAMPLE-CASE-001" fetchImpl={offline} />);
    const hrefs = Array.from(container.querySelectorAll(".case-nav a, .dashboard a")).map((a) => a.getAttribute("href"));
    // one Open link per feature panel; every other screen is reached through the section tabs of the workspace shell
    for (const view of ["map", "summary", "timeline", "co-location", "audit", "reports"]) expect(hrefs).toContain(`/cases/SAMPLE-CASE-001/${view}`);
    expect(container.querySelectorAll(".dashboard a").length).toBe(6);
    expect(container.querySelector("[data-section='report-link'] a")?.getAttribute("href")).toBe("/cases/SAMPLE-CASE-001/reports");
  });
});
