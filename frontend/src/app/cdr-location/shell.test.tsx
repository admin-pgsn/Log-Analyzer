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
import { envelope, errorBody, mockApi } from "../../test/cdr-location/mockApi";
import { App } from "./App";
import { CASE_SECTIONS, SECTIONS, sectionOfRoute, sectionOfView } from "./navigation";
import { CASE_VIEWS, parseRoute } from "./routes";

afterEach(cleanup);

const offline: FetchLike = async () => {
  throw new TypeError("offline");
};

const TITLES = [
  "Home Dashboard",
  "Tower Import & Master Data",
  "Location Analysis",
  "CDR Records & Analysis",
  "Investigation & Correlation",
  "Reports & Evidence",
  "Audit & Custody Trail",
];

describe("navigation model (seven sections)", () => {
  it("has the seven main sections in order", () => {
    expect(SECTIONS.map((s) => s.title)).toEqual(TITLES);
  });

  it("every case screen belongs to exactly one section and no screen is lost", () => {
    const grouped = CASE_SECTIONS.flatMap((s) => s.views);
    expect([...grouped].sort()).toEqual([...CASE_VIEWS, "map"].sort());
    expect(new Set(grouped).size).toBe(grouped.length);
    for (const view of CASE_VIEWS) expect(sectionOfView(view)).toBeDefined();
  });

  it("maps routes to their active section", () => {
    expect(sectionOfRoute(parseRoute("/"))).toBe("home");
    expect(sectionOfRoute(parseRoute("/towers"))).toBe("towers");
    expect(sectionOfRoute(parseRoute("/cases/SAMPLE-CASE-001/map"))).toBe("location");
    expect(sectionOfRoute(parseRoute("/cases/SAMPLE-CASE-001/timeline"))).toBe("records");
    expect(sectionOfRoute(parseRoute("/cases/SAMPLE-CASE-001/co-location"))).toBe("investigation");
    expect(sectionOfRoute(parseRoute("/cases/SAMPLE-CASE-001/evidence"))).toBe("reports");
    expect(sectionOfRoute(parseRoute("/cases/SAMPLE-CASE-001/custody"))).toBe("audit");
    expect(sectionOfRoute(parseRoute("/cases/SAMPLE-CASE-001"))).toBeNull();
  });
});

describe("application shell", () => {
  it("home: sidebar lists all sections; case sections need a case (no dead links)", () => {
    const { container } = render(<App session={productionSession} pathname="/" fetchImpl={offline} />);
    const nav = container.querySelector("nav[aria-label='Main navigation']") as HTMLElement;
    expect(Array.from(nav.querySelectorAll("li [data-label]")).map((l) => l.textContent)).toEqual(TITLES);
    expect(nav.querySelector("a[aria-current='page']")?.textContent).toBe("Home Dashboard");
    expect(nav.querySelector("a[href='/towers']")).not.toBeNull();
    // Without a case, case sections are plain text, not links.
    for (const s of CASE_SECTIONS) {
      const item = nav.querySelector(`li[data-section-id='${s.id}']`);
      expect(item?.querySelector("a")).toBeNull();
      expect(item?.textContent).toContain("open a case first");
    }
    expect(container.querySelector(".case-chip")).toBeNull();
  });

  it("case screen: section links, active section, tabs, breadcrumbs and case context", () => {
    const { container } = render(
      <App session={productionSession} pathname="/cases/SAMPLE-CASE-001/co-location" fetchImpl={offline} />,
    );
    const nav = container.querySelector("nav[aria-label='Main navigation']") as HTMLElement;
    expect(nav.querySelector("a[aria-current='page']")?.textContent).toBe("Investigation & Correlation");
    expect(nav.querySelector("li[data-section-id='location'] a")?.getAttribute("href")).toBe("/cases/SAMPLE-CASE-001/map");
    expect(nav.querySelector("li[data-section-id='audit'] a")?.getAttribute("href")).toBe("/cases/SAMPLE-CASE-001/audit");
    const tabs = Array.from(container.querySelectorAll(".section-tabs a")).map((a) => a.getAttribute("href"));
    expect(tabs).toEqual([
      "/cases/SAMPLE-CASE-001/common-towers",
      "/cases/SAMPLE-CASE-001/co-location",
      "/cases/SAMPLE-CASE-001/anomalies",
      "/cases/SAMPLE-CASE-001/summary",
    ]);
    const crumbs = Array.from(container.querySelectorAll(".breadcrumbs li")).map((li) => li.textContent);
    expect(crumbs).toEqual(["Home", "SAMPLE-CASE-001", "Investigation & Correlation", "Co-location"]);
    expect(container.querySelector(".page-title")?.textContent).toBe("Investigation & Correlation");
    expect(container.querySelector(".case-chip")?.getAttribute("data-case")).toBe("SAMPLE-CASE-001");
    // The real session state is shown; no identity or role is invented.
    expect(screen.getByText(/Session unavailable/)).toBeTruthy();
  });

  it("the map screen is in Location Analysis with its two sibling screens", () => {
    const { container } = render(<App session={productionSession} pathname="/cases/SAMPLE-CASE-001/map" fetchImpl={offline} />);
    expect(Array.from(container.querySelectorAll(".section-tabs a")).map((a) => a.textContent)).toEqual([
      "Tower location map",
      "Geographic search",
      "Movement trajectory",
    ]);
    expect(container.querySelector(".section-tabs a[aria-current='page']")?.getAttribute("href")).toBe("/cases/SAMPLE-CASE-001/map");
  });
});

describe("home dashboard", () => {
  const IMPORTS = /^\/api\/cdr\/towers\/imports\?limit=5$/;

  it("shows the recent tower import batches from the API (no invented statistics)", async () => {
    const api = mockApi([
      {
        match: IMPORTS,
        method: "GET",
        body: envelope([{ batch_id: "b1", status: "awaiting_release", validate_only: false, created_at: "2026-11-08T10:00:00+00:00", counts: { total: 72 } }]),
      },
    ]);
    const { container } = render(<App session={productionSession} pathname="/" fetchImpl={api.fetchImpl} />);
    expect(await screen.findByText("PENDING REVIEW")).toBeTruthy();
    expect(screen.getByText("72")).toBeTruthy();
    expect(container.querySelectorAll("[data-module]").length).toBe(6);
    expect(container.querySelectorAll("form").length).toBe(0);
  });

  it("401 on the import list shows the fixed session message", async () => {
    const api = mockApi([{ match: IMPORTS, method: "GET", status: 401, body: errorBody("UNAUTHENTICATED") }]);
    const { container } = render(<App session={productionSession} pathname="/" fetchImpl={api.fetchImpl} />);
    expect(await screen.findByText(/platform session contract pending\. The request was not authorised/)).toBeTruthy();
    expect(container.querySelector("[data-section='recent-imports'] [data-failure='unauthenticated']")).not.toBeNull();
  });

  it("empty import history says so", async () => {
    const api = mockApi([{ match: IMPORTS, method: "GET", body: envelope([]) }]);
    render(<App session={productionSession} pathname="/" fetchImpl={api.fetchImpl} />);
    expect(await screen.findByText("No import batches.")).toBeTruthy();
  });
});
