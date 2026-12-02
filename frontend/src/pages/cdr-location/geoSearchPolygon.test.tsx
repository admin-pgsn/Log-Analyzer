import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

const maplibre = vi.hoisted(() => {
  const instances: Array<{ handlers: Record<string, unknown>; sources: Record<string, { data: unknown }>; layers: Array<Record<string, unknown>> }> = [];
  class FakeMap {
    handlers: Record<string, unknown> = {};
    sources: Record<string, { data: unknown; setData: (d: unknown) => void }> = {};
    layers: Array<Record<string, unknown>> = [];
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
    addLayer(layer: Record<string, unknown>) {
      this.layers.push(layer);
    }
    remove() {}
  }
  return { instances, FakeMap };
});

vi.mock("maplibre-gl", () => ({ Map: maplibre.FakeMap, setWorkerUrl: () => undefined }));

import { OUTLINE_LINE_LAYER, OUTLINE_SOURCE, OUTLINE_VERTEX_LAYER, outlineCollection } from "../../components/cdr-location/map/MapShell";
import { envelope, errorBody, fillPeriod, LOCATION_META, mockApi } from "../../test/cdr-location/mockApi";
import { areaOf, GeoSearchScreen } from "./GeoSearchScreen";

const PATH = /^\/api\/cdr\/cases\/SAMPLE-CASE-001\/locations\/geo-search$/;
const BASE = { lat: "", lon: "", radiusKm: "", minLat: "", minLon: "", maxLat: "", maxLon: "" };
const TOWERS = [{ tower_version_id: "t1", logical_key: "4G|1", network_generation: "4G", site_name: "SAMPLE Site P", latitude: 27.66, longitude: 85.28 }];

afterEach(() => {
  cleanup();
  maplibre.instances.length = 0;
});

describe("GeoSearchScreen user-drawn polygon (N5)", () => {
  it("validates the vertex count and coordinates on the client", () => {
    const v = (lat: string, lon: string) => ({ lat, lon });
    expect("problem" in areaOf({ ...BASE, type: "polygon", vertices: [v("27.6", "85.2"), v("27.7", "85.3")] })).toBe(true);
    expect("problem" in areaOf({ ...BASE, type: "polygon", vertices: [v("27.6", "85.2"), v("27.7", "85.3"), v("95", "85.3")] })).toBe(true);
    expect("problem" in areaOf({ ...BASE, type: "polygon", vertices: Array.from({ length: 101 }, (_, i) => v(String(27 + i / 1000), "85")) })).toBe(true);
    expect(areaOf({ ...BASE, type: "polygon", vertices: [v("27.6", "85.2"), v("27.6", "85.3"), v("27.7", "85.3")] })).toEqual({
      area: {
        type: "polygon",
        points: [
          { latitude: 27.6, longitude: 85.2 },
          { latitude: 27.6, longitude: 85.3 },
          { latitude: 27.7, longitude: 85.3 },
        ],
      },
    });
  });

  it("builds a closed outline in GeoJSON lon/lat order", () => {
    const data = outlineCollection([
      [27.6, 85.2],
      [27.6, 85.3],
      [27.7, 85.3],
    ]) as { features: Array<{ geometry: { type: string; coordinates: unknown } }> };
    expect(data.features[0].geometry).toEqual({
      type: "LineString",
      coordinates: [
        [85.2, 27.6],
        [85.3, 27.6],
        [85.3, 27.7],
        [85.2, 27.6],
      ],
    });
    expect(data.features.filter((f) => f.geometry.type === "Point")).toHaveLength(3);
  });

  it("adds vertices by clicking the offline map, draws the outline and sends the polygon in the POST body", async () => {
    const api = mockApi([{ match: PATH, method: "POST", body: envelope(TOWERS, { ...LOCATION_META, towers_in_area: 1, total: 1 }, { limit: 100, next_cursor: null }) }]);
    render(<GeoSearchScreen caseId="SAMPLE-CASE-001" fetchImpl={api.fetchImpl} />);
    fireEvent.click(screen.getByLabelText("Drawn polygon"));
    await waitFor(() => expect(maplibre.instances).toHaveLength(1));
    const map = maplibre.instances[0];
    act(() => (map.handlers.load as () => void)());
    const click = map.handlers.click as (e: unknown) => void;
    act(() => click({ lngLat: { lat: 27.65, lng: 85.27 } }));
    act(() => click({ lngLat: { lat: 27.65, lng: 85.29 } }));
    act(() => click({ lngLat: { lat: 27.67, lng: 85.29 } }));
    expect((screen.getByLabelText("Vertex 3 latitude") as HTMLInputElement).value).toBe("27.670000");
    await waitFor(() => expect(map.layers.map((l) => l.id)).toEqual([OUTLINE_LINE_LAYER, OUTLINE_VERTEX_LAYER]));
    const outline = map.sources[OUTLINE_SOURCE].data as { features: Array<{ geometry: { type: string; coordinates: number[][] } }> };
    expect(outline.features[0].geometry.coordinates).toHaveLength(4);
    // A typed fourth vertex.
    fireEvent.click(screen.getByRole("button", { name: "Add vertex" }));
    fireEvent.change(screen.getByLabelText("Vertex 4 latitude"), { target: { value: "27.67" } });
    fireEvent.change(screen.getByLabelText("Vertex 4 longitude"), { target: { value: "85.27" } });
    fillPeriod();
    fireEvent.click(screen.getByRole("button", { name: "Search area" }));
    expect(await screen.findByText("SAMPLE Site P")).toBeTruthy();
    const body = JSON.parse(api.calls[0].body ?? "{}");
    expect(body.area).toEqual({
      type: "polygon",
      points: [
        { latitude: 27.65, longitude: 85.27 },
        { latitude: 27.65, longitude: 85.29 },
        { latitude: 27.67, longitude: 85.29 },
        { latitude: 27.67, longitude: 85.27 },
      ],
    });
    expect(api.calls[0].url).not.toContain("27.6");
  });

  it("refuses an incomplete polygon before any request and shows server shape errors as fixed codes", async () => {
    const api = mockApi([{ match: PATH, method: "POST", status: 400, body: errorBody("VALIDATION_ERROR", [{ issue: "polygon_self_intersecting" }]) }]);
    render(<GeoSearchScreen caseId="SAMPLE-CASE-001" fetchImpl={api.fetchImpl} />);
    fireEvent.click(screen.getByLabelText("Drawn polygon"));
    fillPeriod();
    fireEvent.click(screen.getByRole("button", { name: "Search area" }));
    expect(screen.getByText("A polygon needs between 3 and 100 vertices.")).toBeTruthy();
    expect(api.calls).toHaveLength(0);
    for (let i = 0; i < 4; i++) fireEvent.click(screen.getByRole("button", { name: "Add vertex" }));
    const values = [
      ["27.65", "85.27"],
      ["27.67", "85.29"],
      ["27.65", "85.29"],
      ["27.67", "85.27"],
    ];
    values.forEach(([lat, lon], i) => {
      fireEvent.change(screen.getByLabelText(`Vertex ${i + 1} latitude`), { target: { value: lat } });
      fireEvent.change(screen.getByLabelText(`Vertex ${i + 1} longitude`), { target: { value: lon } });
    });
    fireEvent.click(screen.getByRole("button", { name: "Search area" }));
    expect(await screen.findByText("The request is invalid.")).toBeTruthy();
    expect(screen.getByText("polygon_self_intersecting")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Clear vertices" }));
    expect(screen.getByText("Vertices: 0")).toBeTruthy();
  });
});

describe("GeoSearchScreen map clicks for the circle and the box", () => {
  it("a click sets the circle centre (with a suggested radius) and two clicks set a bounding box", async () => {
    const api = mockApi([]);
    render(<GeoSearchScreen caseId="SAMPLE-CASE-001" fetchImpl={api.fetchImpl} />);
    await waitFor(() => expect(maplibre.instances).toHaveLength(1));
    const map = maplibre.instances[0];
    act(() => (map.handlers.load as () => void)());
    const click = map.handlers.click as (e: unknown) => void;
    act(() => click({ lngLat: { lat: 27.7, lng: 85.3 } }));
    expect((screen.getByLabelText("Centre latitude") as HTMLInputElement).value).toBe("27.700000");
    expect((screen.getByLabelText("Centre longitude") as HTMLInputElement).value).toBe("85.300000");
    expect((screen.getByLabelText("Radius (km, max 50)") as HTMLInputElement).value).toBe("2");
    await waitFor(() => expect(map.sources[OUTLINE_SOURCE]).toBeTruthy()); // the circle is drawn
    fireEvent.click(screen.getByLabelText("Bounding box"));
    act(() => click({ lngLat: { lat: 27.8, lng: 85.4 } }));
    act(() => click({ lngLat: { lat: 27.6, lng: 85.2 } }));
    expect((screen.getByLabelText("Min latitude") as HTMLInputElement).value).toBe("27.600000");
    expect((screen.getByLabelText("Max latitude") as HTMLInputElement).value).toBe("27.800000");
    expect((screen.getByLabelText("Min longitude") as HTMLInputElement).value).toBe("85.200000");
    expect((screen.getByLabelText("Max longitude") as HTMLInputElement).value).toBe("85.400000");
  });
});
