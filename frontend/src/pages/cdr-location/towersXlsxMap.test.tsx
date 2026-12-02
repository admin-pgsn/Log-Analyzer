import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

const maplibre = vi.hoisted(() => {
  const instances: Array<{ handlers: Record<string, unknown>; sources: Record<string, { data: unknown }> }> = [];
  class FakeMap {
    handlers: Record<string, unknown> = {};
    sources: Record<string, { data: unknown; setData: (d: unknown) => void }> = {};
    constructor() {
      instances.push(this);
    }
    on(event: string, a: unknown, b?: unknown) {
      this.handlers[b ? `${event}:${String(a)}` : event] = b ?? a;
      return this;
    }
    getSource(id: string) {
      return this.sources[id];
    }
    addSource(id: string, spec: { data: unknown }) {
      const source = {
        data: spec.data,
        setData(d: unknown) {
          source.data = d;
        },
      };
      this.sources[id] = source;
    }
    addLayer() {}
    remove() {}
  }
  return { instances, FakeMap };
});

vi.mock("maplibre-gl", () => ({ Map: maplibre.FakeMap, setWorkerUrl: () => undefined }));

import { POINT_LAYER, POINT_SOURCE } from "../../components/cdr-location/map/MapShell";
import { envelope, mockApi, type MockRoute } from "../../test/cdr-location/mockApi";
import { towerPoints, TowersScreen, XLSX_MEDIA_TYPE } from "./TowersScreen";

const T1 = "aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee";
const T2 = "aaaaaaaa-bbbb-4ccc-8ddd-ffffffffffff";
const TOWERS = [
  { tower_version_id: T1, logical_key: "4G|1", network_generation: "4G", site_name: "SAMPLE Site Alpha", latitude: 27.7172, longitude: 85.324 },
  { tower_version_id: T2, logical_key: "4G|2", network_generation: "4G", site_name: "SAMPLE Site Beta", latitude: null, longitude: null },
];

function routes(extra: MockRoute[] = []): MockRoute[] {
  return [
    ...extra,
    { match: /^\/api\/cdr\/towers\/imports\?/, method: "GET", body: envelope([], {}, { limit: 20, next_cursor: null }) },
    { match: /^\/api\/cdr\/towers\?/, method: "GET", body: envelope(TOWERS, {}, { limit: 50, next_cursor: null }) },
    { match: /^\/api\/cdr\/towers\/[^/]+\/(history|verifications)$/, method: "GET", body: envelope([]) },
    { match: /^\/api\/cdr\/towers\/[^/?]+$/, method: "GET", body: envelope(TOWERS[0]) },
  ];
}

afterEach(() => {
  cleanup();
  maplibre.instances.length = 0;
});

describe("TowersScreen XLSX upload (O3 proposed default)", () => {
  it("sends an .xlsx file as a raw body with the XLSX media type", async () => {
    const api = mockApi(
      routes([{ match: /^\/api\/cdr\/towers\/import\?/, method: "POST", status: 202, body: envelope({ batch_id: "b", status: "awaiting_release" }) }]),
    );
    render(<TowersScreen fetchImpl={api.fetchImpl} />);
    const file = new File(["PK"], "towers_list.xlsx", { type: XLSX_MEDIA_TYPE });
    fireEvent.change(screen.getByLabelText("Tower list file (.csv or .xlsx)"), { target: { files: [file] } });
    fireEvent.change(screen.getByLabelText("Effective from"), { target: { value: "2026-01-01T00:00" } });
    fireEvent.click(screen.getByRole("button", { name: "Upload file" }));
    expect(await screen.findByText(/Upload accepted \(HTTP 202\)/)).toBeTruthy();
    const post = api.calls.find((c) => c.method === "POST");
    expect(post?.headers["content-type"]).toBe(XLSX_MEDIA_TYPE);
    expect(new URL(post?.url ?? "", "http://x").searchParams.get("filename")).toBe("towers_list.xlsx");
  });

  it("refuses .xls before any request", () => {
    const api = mockApi(routes());
    render(<TowersScreen fetchImpl={api.fetchImpl} />);
    fireEvent.change(screen.getByLabelText("Tower list file (.csv or .xlsx)"), { target: { files: [new File(["a"], "old.xls")] } });
    fireEvent.change(screen.getByLabelText("Effective from"), { target: { value: "2026-01-01T00:00" } });
    fireEvent.click(screen.getByRole("button", { name: "Upload file" }));
    expect(screen.getByText(/Only \.csv or \.xlsx/)).toBeTruthy();
    expect(api.calls.some((c) => c.method === "POST")).toBe(false);
  });
});

describe("TowersScreen register map", () => {
  it("only points with coordinates are drawn", () => {
    expect(towerPoints(TOWERS as never)).toEqual([{ id: T1, latitude: 27.7172, longitude: 85.324 }]);
  });

  it("loads the map only on request and opens tower details from a point", async () => {
    const api = mockApi(routes());
    const { container } = render(<TowersScreen fetchImpl={api.fetchImpl} />);
    await screen.findByText("SAMPLE Site Alpha");
    expect(maplibre.instances).toHaveLength(0); // no MapLibre until asked
    fireEvent.click(screen.getByRole("button", { name: "Show towers on map" }));
    await waitFor(() => expect(maplibre.instances).toHaveLength(1));
    expect(container.querySelector("[data-section='tower-map']")?.textContent).toContain("(1 of 2)");
    const map = maplibre.instances[0];
    act(() => (map.handlers.load as () => void)());
    await waitFor(() => expect(map.sources[POINT_SOURCE]).toBeDefined());
    const click = map.handlers[`click:${POINT_LAYER}`] as (e: unknown) => void;
    act(() => click({ features: [{ properties: { id: T1 } }] }));
    expect(await screen.findByText("Version history (oldest first)")).toBeTruthy();
    expect(api.calls.some((c) => c.url === `/api/cdr/towers/${T1}`)).toBe(true);
    fireEvent.click(screen.getByRole("button", { name: "Hide map" }));
    expect(container.querySelector("[data-section='tower-map']")).toBeNull();
  });
});
