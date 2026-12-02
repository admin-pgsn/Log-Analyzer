import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

const maplibre = vi.hoisted(() => {
  const instances: Array<{
    options: Record<string, unknown>;
    handlers: Record<string, unknown>;
    sources: Record<string, { data: unknown; spec: Record<string, unknown>; setData: (d: unknown) => void }>;
    layers: Array<Record<string, unknown>>;
    eased: unknown[];
  }> = [];
  class FakeMap {
    options: Record<string, unknown>;
    handlers: Record<string, unknown> = {};
    sources: Record<string, { data: unknown; spec: Record<string, unknown>; setData: (d: unknown) => void }> = {};
    layers: Array<Record<string, unknown>> = [];
    constructor(options: Record<string, unknown>) {
      this.options = options;
      instances.push(this);
    }
    on(event: string, a: unknown, b?: unknown) {
      this.handlers[b ? `${event}:${String(a)}` : event] = b ?? a;
      return this;
    }
    getSource(id: string) {
      return this.sources[id];
    }
    eased: unknown[] = [];
    addSource(id: string, spec: { data: unknown }) {
      const source = {
        spec,
        data: spec.data,
        setData(d: unknown) {
          source.data = d;
        },
        getClusterExpansionZoom: async (clusterId: number) => 9 + clusterId,
      };
      this.sources[id] = source;
    }
    easeTo(options: unknown) {
      this.eased.push(options);
    }
    addLayer(layer: Record<string, unknown>) {
      this.layers.push(layer);
    }
    remove() {}
  }
  return { instances, FakeMap };
});

vi.mock("maplibre-gl", () => ({ Map: maplibre.FakeMap, setWorkerUrl: () => undefined }));

import { describePostScreen } from "../../test/cdr-location/postScreenSuite";
import { envelope, fillIdentifiers, fillPeriod, IDENTIFIERS, LOCATION_META, mockApi } from "../../test/cdr-location/mockApi";
import { CLUSTER_LAYER, CLUSTER_OPTIONS, POINT_LAYER, POINT_SOURCE } from "../../components/cdr-location/map/MapShell";
import { recentPeriod } from "../../components/cdr-location/forms";
import { LocationMapScreen } from "./LocationMapScreen";

const PATH = /^\/api\/cdr\/cases\/SAMPLE-CASE-001\/locations\/map$/;
const DATA = {
  towers: [
    {
      tower_version_id: "t1",
      logical_key: "4G|429|01|1|2",
      network_generation: "4G",
      latitude: 27.7,
      longitude: 85.3,
      site_name: "SAMPLE Site A",
      district: "Kathmandu",
      coordinates_status: "verified",
      event_count: 5,
      first_seen: "2026-01-01T08:00:00+05:45",
      last_seen: "2026-01-01T18:00:00+05:45",
    },
  ],
  sites: [
    { latitude: 27.7, longitude: 85.3, site_name: "SAMPLE Site A", tower_version_ids: ["t1"], generations: ["4G"], event_count: 5 },
  ],
  unlocated: { no_cell_data: 3, no_tower_match: 1 },
  records_considered: 9,
  partial: false,
  map_data: "UNAVAILABLE: no base map or boundary data; tower points only",
};

afterEach(() => {
  cleanup();
  maplibre.instances.length = 0;
});

describePostScreen({
  name: "LocationMapScreen",
  render: (fetchImpl) => <LocationMapScreen caseId="SAMPLE-CASE-001" fetchImpl={fetchImpl} />,
  path: PATH,
  identifiers: [IDENTIFIERS[0]],
  submit: "Show towers",
  success: envelope(DATA, LOCATION_META),
  assertSuccess: (container) => {
    expect(container.textContent).toContain("UNAVAILABLE");
    // the records that could not be placed are one summary line; the reasons are in words, not codes
    fireEvent.click(screen.getByRole("button", { name: /not placed on the map/ }));
    expect(screen.getByText(/no cell data in the record/)).toBeTruthy();
    expect(screen.getByText(/tower not found in the tower file/)).toBeTruthy();
    expect(container.textContent).not.toMatch(/no_cell_data|no_tower_match/);
    expect(screen.getByText("SAMPLE Site A")).toBeTruthy();
  },
  empty: envelope({ ...DATA, towers: [], sites: [], unlocated: {} }, LOCATION_META),
  emptyText: /No located tower sites/,
  // the separate "serving-tower" notice was merged into the map shell's approximate-location notice (map page clean-up 2026-11-17)
  notices: ["map-data-unavailable", "approximate-location"],
});

describe("LocationMapScreen map integration", () => {
  it("draws site points from inline GeoJSON on the offline map and shows details on selection", async () => {
    const api = mockApi([{ match: PATH, method: "POST", body: envelope(DATA, LOCATION_META) }]);
    render(<LocationMapScreen caseId="SAMPLE-CASE-001" fetchImpl={api.fetchImpl} />);
    await waitFor(() => expect(maplibre.instances).toHaveLength(1));
    const map = maplibre.instances[0];
    act(() => (map.handlers.load as () => void)());
    fillPeriod();
    fillIdentifiers([IDENTIFIERS[0]]);
    fireEvent.click(screen.getByLabelText(/4G/));
    fireEvent.click(screen.getByRole("button", { name: "Show towers" }));
    await screen.findByText(/Generated at/);
    await waitFor(() => expect(map.layers).toHaveLength(2));
    expect(map.layers.map((l) => l.id)).toEqual([CLUSTER_LAYER, POINT_LAYER]);
    expect(map.layers[1]).toMatchObject({ id: POINT_LAYER, type: "circle", source: POINT_SOURCE });
    expect(map.layers[1].filter).toEqual(["!", ["has", "point_count"]]);
    expect(map.layers[0].filter).toEqual(["has", "point_count"]);
    expect(map.sources[POINT_SOURCE].spec).toMatchObject(CLUSTER_OPTIONS);
    const data = map.sources[POINT_SOURCE].data as { features: Array<{ geometry: { coordinates: number[] } }> };
    expect(data.features[0].geometry.coordinates).toEqual([85.3, 27.7]);
    // Style stays the local empty style: no tiles, glyphs or URLs.
    expect(JSON.stringify(map.options.style)).not.toMatch(/https?:|glyphs|tiles/);
    expect(JSON.parse(api.calls[0].body ?? "{}").generations).toEqual(["4G"]);

    // Select on the map (click handler on the point layer).
    const click = map.handlers[`click:${POINT_LAYER}`] as (e: unknown) => void;
    act(() => click({ features: [{ properties: { id: "27.700000,85.300000" } }] }));
    expect(screen.getByText("Selected site: SAMPLE Site A")).toBeTruthy();
    expect(screen.getByText("4G|429|01|1|2")).toBeTruthy();

    // Clicking a group zooms in to its expansion zoom (display only; no request).
    const callsBefore = api.calls.length;
    const clusterClick = map.handlers[`click:${CLUSTER_LAYER}`] as (e: unknown) => void;
    act(() => clusterClick({ features: [{ properties: { cluster_id: 2 }, geometry: { type: "Point", coordinates: [85.3, 27.7] } }] }));
    await waitFor(() => expect(map.eased).toContainEqual({ center: [85.3, 27.7], zoom: 11 }));
    expect(api.calls.length).toBe(callsBefore);
    expect(screen.getByText(/Nearby sites are grouped on the map/)).toBeTruthy();
  });

  it("selects a site from the accessible table too", async () => {
    const api = mockApi([{ match: PATH, method: "POST", body: envelope(DATA, LOCATION_META) }]);
    render(<LocationMapScreen caseId="SAMPLE-CASE-001" fetchImpl={api.fetchImpl} />);
    fillPeriod();
    fireEvent.click(screen.getByRole("button", { name: "Show towers" }));
    fireEvent.click(await screen.findByRole("button", { name: "Details" }));
    expect(screen.getByText("Selected site: SAMPLE Site A")).toBeTruthy();
    expect(JSON.parse(api.calls[0].body ?? "{}").entities).toEqual([]);
  });
});

describe("LocationMapScreen clean layout (2026-11-17)", () => {
  it("draws no empty result cards and no unusable coverage option before there is data", () => {
    const api = mockApi([]);
    const { container } = render(<LocationMapScreen caseId="SAMPLE-CASE-001" fetchImpl={api.fetchImpl} />);
    expect(container.querySelector(".results-panel")).toBeNull();
    expect(container.querySelector(".map-workspace.no-results")).not.toBeNull();
    expect(screen.queryByText("Coverage areas")).toBeNull();
    expect(container.querySelector("details.filter-more")).not.toBeNull(); // tower / LAC / area, generations and layers are collapsed
    expect(api.calls).toHaveLength(0); // without autoLoad nothing is requested until "Show towers"
  });

  it("autoLoad enters the last 12 months and loads the tower map once, with a compact unlocated table and no side panel", async () => {
    const api = mockApi([{ match: PATH, method: "POST", body: envelope(DATA, LOCATION_META) }]);
    const { container } = render(<LocationMapScreen caseId="SAMPLE-CASE-001" fetchImpl={api.fetchImpl} autoLoad />);
    await screen.findByText(/Generated at/);
    expect(api.calls).toHaveLength(1);
    const body = JSON.parse(api.calls[0].body ?? "{}");
    const days = (Date.parse(body.time_to) - Date.parse(body.time_from)) / 86_400_000;
    expect(days).toBeGreaterThan(364);
    expect(days).toBeLessThanOrEqual(366); // the API accepts at most 366 days
    expect(body.entities).toEqual([]);
    expect(container.querySelector(".results-panel")).toBeNull(); // the side panel is for events / movement only
    fireEvent.click(screen.getByRole("button", { name: /not placed on the map/ }));
    expect(container.querySelector(".unlocated-reasons")?.textContent).toContain("no cell data in the record");
    expect(container.querySelector("[data-notice='tower-data']")).toBeNull(); // sites are known: the import hint is not needed
  });

  it("shows one summary line instead of four tiles, one caution, a plain heading and the time to the minute", async () => {
    const api = mockApi([{ match: PATH, method: "POST", body: envelope(DATA, LOCATION_META) }]);
    const { container } = render(<LocationMapScreen caseId="SAMPLE-CASE-001" fetchImpl={api.fetchImpl} autoLoad />);
    await screen.findByText(/Generated at/);
    expect(screen.getByRole("heading", { level: 2, name: "Tower map" })).toBeTruthy(); // not "... – case <id>"
    const line = container.querySelector(".map-summary")?.textContent ?? "";
    expect(line).toMatch(/1 tower site · 9 records · 4 not placed on the map/);
    expect(container.querySelector("[data-section='stats']")).toBeNull();
    expect(container.textContent).not.toMatch(/Tower versions|Records without location|server time/);
    expect(container.querySelectorAll("[data-notice='approximate-location'], [data-notice='serving-tower']")).toHaveLength(1);
    expect(container.querySelector(".generated")?.textContent).toMatch(/^Generated at \d{2} \w{3} \d{4}, \d{2}:\d{2}/);
    expect(container.querySelector(".generated")?.textContent).not.toMatch(/\d{2}:\d{2}:\d{2}|\.\d{3,}/); // no seconds, no raw ISO
  });

  it("names a tower the same way on the map and in the table, and a table row selects it", async () => {
    const withKey = { ...DATA, towers: [{ ...DATA.towers[0], logical_key: "4G:404-45:ECI=9100" }] };
    const api = mockApi([{ match: PATH, method: "POST", body: envelope(withKey, LOCATION_META) }]);
    const { container } = render(<LocationMapScreen caseId="SAMPLE-CASE-001" fetchImpl={api.fetchImpl} autoLoad />);
    const row = (await screen.findByText("SAMPLE Site A")).closest("tr") as HTMLElement;
    expect(within(row).getByText("ECI 9100")).toBeTruthy(); // the same name the map label uses
    expect(container.querySelector(".selected-line")).toBeNull();
    fireEvent.click(row);
    expect(container.querySelector(".selected-line")?.textContent).toMatch(/Selected:.*SAMPLE Site A/);
    fireEvent.click(screen.getByRole("button", { name: "Clear" }));
    expect(container.querySelector(".selected-line")).toBeNull();
  });

  it("uses plain wording in the query panel", () => {
    const api = mockApi([]);
    const { container } = render(<LocationMapScreen caseId="SAMPLE-CASE-001" fetchImpl={api.fetchImpl} />);
    expect(container.textContent).not.toMatch(/sent only|request body|UTC offset|local time;/);
    expect(screen.getByText(/Subscriber \/ device|Number or device/)).toBeTruthy();
  });

  it("recentPeriod gives local datetime-local values ending now", () => {
    const now = new Date(2026, 10, 17, 16, 5, 59);
    expect(recentPeriod(365, now)).toEqual({ from: "2025-11-17T16:05:00", to: "2026-11-17T16:05:00" });
  });
});
