import "maplibre-gl/dist/maplibre-gl.css";

import {
  Map as MapLibreMap,
  setWorkerUrl,
  type GeoJSONSource,
  type GeoJSONSourceSpecification,
  type MapLayerMouseEvent,
  type MapMouseEvent,
} from "maplibre-gl";
// The worker is a self-contained module file. Vite emits it as a same-origin asset, and
// MapLibre then starts it with `new Worker(url, { type: "module" })` (CSP worker-src 'self').
// Without this, MapLibre would resolve a worker file next to the bundle that is not emitted.
import workerUrl from "maplibre-gl/dist/maplibre-gl-worker.mjs?url";
import { useEffect, useRef, useState } from "react";

setWorkerUrl(workerUrl);

import { ApproximateLocationNotice } from "../components/Notices";
import { DEMO_INDIA_STYLE, DEMO_MAP_DETAIL, DEMO_MAP_LABEL, demoMapActive } from "./demoMap";
import { INDIA_CENTER, defaultMapCenter } from "./emptyStyle";
import { OPEN_TOWER_DETAIL, OSM_DETAIL, OSM_LABEL, OSM_STYLE, type OpenTower } from "./openMap";
import { MAP_CONFIG } from "./mapConfig";

export type MapStatus = "starting" | "ready" | "webgl-unavailable" | "error";

/** A tower/site point drawn from API data (inline GeoJSON - no tile or glyph request). */
export type MapPoint = { id: string; latitude: number; longitude: number };

/** A user-entered outline (D3-07 polygon search); [latitude, longitude] vertices. */
export type MapOutline = Array<[number, number]>;

/** A located subscriber event (position of its serving-tower site; never a device position). */
export type MapEvent = { id: string; latitude: number; longitude: number };
/** Text drawn next to a point as an HTML overlay (no glyph/font request). */
export type MapLabel = { id: string; latitude: number; longitude: number; text: string; kind?: "tower" | "stay" };
/** Coverage circle; only drawn when the tower master data supplies a radius (never assumed). */
export type MapCoverage = { id: string; latitude: number; longitude: number; radiusM: number };

export type MapShellProps = {
  points?: MapPoint[];
  onSelect?: (id: string) => void;
  /** Subscriber events (serving-tower position of each located event). */
  events?: MapEvent[];
  selectedEventId?: string | null;
  onSelectEvent?: (id: string) => void;
  /** Movement trajectory: [latitude, longitude] stays in time order (straight lines, not a route). */
  trajectory?: Array<[number, number]>;
  labels?: MapLabel[];
  coverage?: MapCoverage[];
  /** Zoom to the data whenever points/events change. */
  fit?: boolean;
  /** Centre the map on this position when `id` changes (a site chosen in the table). */
  focus?: { id: string; latitude: number; longitude: number } | null;
  /** "large" fills the map workspace. */
  size?: "default" | "large";
  /** Called with the clicked position (D3-07: add a polygon vertex). */
  onMapClick?: (latitude: number, longitude: number) => void;
  outline?: MapOutline;
  /** "osm": real OpenStreetMap raster base map (opt-in, internet needed). Default: the offline style. */
  basemap?: "default" | "osm";
  /** Open crowd-sourced towers read from a local file (separate orange layer). */
  openTowers?: OpenTower[];
};

export const POINT_SOURCE = "d3-points";
export const POINT_LAYER = "d3-points-circles";
/** N4: nearby site points are grouped on screen (display only; the data are not changed). */
export const CLUSTER_LAYER = "d3-points-clusters";
export const EVENT_SOURCE = "d3-events";
export const EVENT_LAYER = "d3-events-circles";
export const EVENT_SELECTED_LAYER = "d3-events-selected";
export const TRAJECTORY_SOURCE = "d3-trajectory";
export const TRAJECTORY_LAYER = "d3-trajectory-line";
export const COVERAGE_SOURCE = "d3-coverage";
export const COVERAGE_FILL_LAYER = "d3-coverage-fill";
export const COVERAGE_LINE_LAYER = "d3-coverage-line";
export const OPEN_TOWER_SOURCE = "d3-open-towers";
export const OPEN_TOWER_LAYER = "d3-open-towers-circles";
export const OPEN_TOWER_CLUSTER_LAYER = "d3-open-towers-clusters";
export const OUTLINE_SOURCE = "d3-outline";
export const OUTLINE_LINE_LAYER = "d3-outline-line";
export const OUTLINE_VERTEX_LAYER = "d3-outline-vertices";
// Display parameters of the on-screen grouping (not analysis thresholds).
export const CLUSTER_OPTIONS = { cluster: true, clusterRadius: 40, clusterMaxZoom: 12 } as const;

const STATUS_TEXT: Record<Exclude<MapStatus, "ready">, string> = {
  starting: "Starting the offline map…",
  "webgl-unavailable": "Map unavailable: this browser does not provide WebGL.",
  error: "Map unavailable: the map could not be started.",
};

function isWebglError(error: unknown): boolean {
  return error instanceof Error && /webgl/i.test(error.message);
}

function finite(lat: number, lon: number): boolean {
  return Number.isFinite(lat) && Number.isFinite(lon);
}

function featureCollection(points: MapPoint[]): GeoJSONSourceSpecification["data"] {
  return {
    type: "FeatureCollection",
    features: points
      .filter((p) => finite(p.latitude, p.longitude))
      .map((p) => ({
        type: "Feature",
        geometry: { type: "Point", coordinates: [p.longitude, p.latitude] },
        properties: { id: p.id },
      })),
  };
}

/** Closed outline (when 3+ vertices) plus the vertices, in GeoJSON [lon, lat] order. */
export function outlineCollection(outline: MapOutline): GeoJSONSourceSpecification["data"] {
  const vertices = outline.filter(([lat, lon]) => finite(lat, lon));
  const ring = vertices.map(([lat, lon]) => [lon, lat]);
  const features: Array<Record<string, unknown>> = vertices.map(([lat, lon], index) => ({
    type: "Feature",
    geometry: { type: "Point", coordinates: [lon, lat] },
    properties: { vertex: index + 1 },
  }));
  if (ring.length >= 2) {
    features.unshift({
      type: "Feature",
      geometry: { type: "LineString", coordinates: ring.length >= 3 ? [...ring, ring[0]] : ring },
      properties: {},
    });
  }
  return { type: "FeatureCollection", features } as GeoJSONSourceSpecification["data"];
}

function eventCollection(events: MapEvent[], selectedId: string | null): GeoJSONSourceSpecification["data"] {
  return {
    type: "FeatureCollection",
    features: events
      .filter((e) => finite(e.latitude, e.longitude))
      .map((e) => ({
        type: "Feature",
        geometry: { type: "Point", coordinates: [e.longitude, e.latitude] },
        properties: { id: e.id, selected: e.id === selectedId },
      })),
  };
}

function trajectoryCollection(trajectory: Array<[number, number]>): GeoJSONSourceSpecification["data"] {
  const line = trajectory.filter(([lat, lon]) => finite(lat, lon)).map(([lat, lon]) => [lon, lat]);
  return {
    type: "FeatureCollection",
    features: line.length >= 2 ? [{ type: "Feature", geometry: { type: "LineString", coordinates: line }, properties: {} }] : [],
  };
}

/** Circle polygon (64 vertices) around a centre; radius in metres on a spherical earth (display only). */
export function circlePolygon(latitude: number, longitude: number, radiusM: number): number[][] {
  const ring: number[][] = [];
  const dLat = radiusM / 111320;
  const dLon = radiusM / (111320 * Math.max(0.01, Math.cos((latitude * Math.PI) / 180)));
  for (let i = 0; i <= 64; i += 1) {
    const a = (i / 64) * 2 * Math.PI;
    ring.push([longitude + dLon * Math.cos(a), latitude + dLat * Math.sin(a)]);
  }
  return ring;
}

function coverageCollection(coverage: MapCoverage[]): GeoJSONSourceSpecification["data"] {
  return {
    type: "FeatureCollection",
    features: coverage
      .filter((c) => finite(c.latitude, c.longitude) && Number.isFinite(c.radiusM) && c.radiusM > 0)
      .map((c) => ({
        type: "Feature",
        geometry: { type: "Polygon", coordinates: [circlePolygon(c.latitude, c.longitude, c.radiusM)] },
        properties: { id: c.id },
      })),
  };
}

type Overlay = { id: string; x: number; y: number; text: string; kind: string };

/**
 * Offline map shell: local empty style only, no tiles, glyphs or external requests. Optional
 * `points` are drawn as circles from an inline GeoJSON source (no labels, so no glyphs); nearby
 * points are grouped at low zoom (click a group to zoom in). An optional `outline` is drawn as
 * a line with its vertices, and `onMapClick` reports clicked positions.
 */
export function MapShell({
  points, onSelect, onMapClick, outline, events, selectedEventId = null, onSelectEvent, trajectory, labels, coverage,
  fit = false, focus = null, size = "default", basemap = "default", openTowers,
}: MapShellProps = {}) {
  const container = useRef<HTMLDivElement>(null);
  const mapRef = useRef<MapLibreMap | null>(null);
  const onSelectRef = useRef(onSelect);
  onSelectRef.current = onSelect;
  const onMapClickRef = useRef(onMapClick);
  onMapClickRef.current = onMapClick;
  const onSelectEventRef = useRef(onSelectEvent);
  onSelectEventRef.current = onSelectEvent;
  const [status, setStatus] = useState<MapStatus>("starting");
  const [demo] = useState(demoMapActive); // DEMO background (local synthetic grid), opt-in
  const [overlays, setOverlays] = useState<Overlay[]>([]);
  const osm = basemap === "osm";

  useEffect(() => {
    if (!container.current) return undefined;
    setStatus("starting"); // a changed base map starts a new map; the effects below draw the layers again
    let map: MapLibreMap;
    try {
      map = new MapLibreMap({
        container: container.current,
        style: osm ? OSM_STYLE : demo ? DEMO_INDIA_STYLE : MAP_CONFIG.style,
        center: demo || osm ? INDIA_CENTER : defaultMapCenter(),
        zoom: 6,
        attributionControl: false,
        maplibreLogo: false,
        collectResourceTiming: false,
      });
    } catch (error) {
      setStatus(isWebglError(error) ? "webgl-unavailable" : "error");
      return undefined;
    }
    mapRef.current = map;
    map.on("load", () => setStatus("ready"));
    map.on("error", () => setStatus("error"));
    map.on("click", (event: MapMouseEvent) => {
      const handler = onMapClickRef.current;
      if (handler && event.lngLat) handler(event.lngLat.lat, event.lngLat.lng);
    });
    return () => {
      mapRef.current = null;
      map.remove();
    };
  }, [osm]); // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => {
    const map = mapRef.current;
    if (!map || status !== "ready" || !points) return;
    const data = featureCollection(points);
    const existing = map.getSource(POINT_SOURCE) as GeoJSONSource | undefined;
    if (existing) {
      existing.setData(data);
      return;
    }
    map.addSource(POINT_SOURCE, { type: "geojson", data, ...CLUSTER_OPTIONS });
    map.addLayer({
      id: CLUSTER_LAYER,
      type: "circle",
      source: POINT_SOURCE,
      filter: ["has", "point_count"],
      paint: {
        "circle-radius": ["step", ["get", "point_count"], 11, 10, 15, 50, 20],
        "circle-color": "#0089DD",
        "circle-stroke-color": "#0079C6",
        "circle-stroke-width": 2,
      },
    });
    map.addLayer({
      id: POINT_LAYER,
      type: "circle",
      source: POINT_SOURCE,
      filter: ["!", ["has", "point_count"]],
      paint: {
        "circle-radius": 7,
        "circle-color": "#0079C6",
        "circle-stroke-color": "#ffffff",
        "circle-stroke-width": 1.5,
      },
    });
    map.on("click", POINT_LAYER, (event: MapLayerMouseEvent) => {
      const id = event.features?.[0]?.properties?.id;
      if (typeof id === "string") onSelectRef.current?.(id);
    });
    map.on("click", CLUSTER_LAYER, (event: MapLayerMouseEvent) => {
      const feature = event.features?.[0];
      const clusterId = feature?.properties?.cluster_id;
      const geometry = feature?.geometry;
      if (typeof clusterId !== "number" || geometry?.type !== "Point") return;
      const source = map.getSource(POINT_SOURCE) as GeoJSONSource | undefined;
      void source
        ?.getClusterExpansionZoom(clusterId)
        .then((zoom) => map.easeTo({ center: geometry.coordinates as [number, number], zoom }))
        .catch(() => undefined);
    });
  }, [points, status]);

  // Centre on the site chosen in the table (guarded: absent in test doubles).
  useEffect(() => {
    const map = mapRef.current;
    if (!map || status !== "ready" || !focus || typeof map.easeTo !== "function") return;
    const zoom = typeof map.getZoom === "function" ? Math.max(map.getZoom(), 9) : 9;
    map.easeTo({ center: [focus.longitude, focus.latitude], zoom, duration: 400 });
  }, [focus?.id, status]); // eslint-disable-line react-hooks/exhaustive-deps

  // Fit the view to the drawn data (guarded: absent in test doubles).
  useEffect(() => {
    const map = mapRef.current;
    if (!map || status !== "ready" || !fit || typeof map.fitBounds !== "function") return;
    const all = [
      ...(points ?? []).map((p): [number, number] => [p.latitude, p.longitude]),
      ...(events ?? []).map((e): [number, number] => [e.latitude, e.longitude]),
    ].filter(([lat, lon]) => finite(lat, lon));
    if (!all.length) return;
    const lats = all.map((a) => a[0]);
    const lons = all.map((a) => a[1]);
    map.fitBounds([[Math.min(...lons), Math.min(...lats)], [Math.max(...lons), Math.max(...lats)]], { padding: 80, maxZoom: 13, duration: 0 });
  }, [points, events, fit, status]);

  useEffect(() => {
    const map = mapRef.current;
    if (!map || status !== "ready" || !openTowers) return;
    const data = featureCollection(openTowers);
    const existing = map.getSource(OPEN_TOWER_SOURCE) as GeoJSONSource | undefined;
    if (!existing && openTowers.length === 0) return; // nothing loaded: no source or layer is created
    if (existing) {
      existing.setData(data);
    } else {
      const below = typeof map.getLayer === "function" && map.getLayer(CLUSTER_LAYER) ? CLUSTER_LAYER : undefined; // the case's own sites stay on top
      map.addSource(OPEN_TOWER_SOURCE, { type: "geojson", data, ...CLUSTER_OPTIONS });
      map.addLayer({ id: OPEN_TOWER_CLUSTER_LAYER, type: "circle", source: OPEN_TOWER_SOURCE, filter: ["has", "point_count"],
        paint: { "circle-radius": ["step", ["get", "point_count"], 11, 10, 15, 50, 20], "circle-color": "#E8873A", "circle-opacity": 0.75, "circle-stroke-color": "#9A4A0F", "circle-stroke-width": 2 } }, below);
      map.addLayer({ id: OPEN_TOWER_LAYER, type: "circle", source: OPEN_TOWER_SOURCE, filter: ["!", ["has", "point_count"]],
        paint: { "circle-radius": 4.5, "circle-color": "#E8873A", "circle-stroke-color": "#9A4A0F", "circle-stroke-width": 1 } }, below);
      map.on("click", OPEN_TOWER_CLUSTER_LAYER, (event: MapLayerMouseEvent) => {
        const feature = event.features?.[0];
        const clusterId = feature?.properties?.cluster_id;
        const geometry = feature?.geometry;
        if (typeof clusterId !== "number" || geometry?.type !== "Point") return;
        const source = map.getSource(OPEN_TOWER_SOURCE) as GeoJSONSource | undefined;
        void source?.getClusterExpansionZoom(clusterId).then((zoom) => map.easeTo({ center: geometry.coordinates as [number, number], zoom })).catch(() => undefined);
      });
    }
    if (typeof map.fitBounds === "function" && openTowers.length && !(points && points.length)) {
      const lats = openTowers.map((t) => t.latitude);
      const lons = openTowers.map((t) => t.longitude);
      map.fitBounds([[Math.min(...lons), Math.min(...lats)], [Math.max(...lons), Math.max(...lats)]], { padding: 60, maxZoom: 10, duration: 0 });
    }
  }, [openTowers, status]); // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => {
    const map = mapRef.current;
    if (!map || status !== "ready" || !coverage) return;
    const data = coverageCollection(coverage);
    const existing = map.getSource(COVERAGE_SOURCE) as GeoJSONSource | undefined;
    if (existing) {
      existing.setData(data);
      return;
    }
    map.addSource(COVERAGE_SOURCE, { type: "geojson", data });
    map.addLayer({ id: COVERAGE_FILL_LAYER, type: "fill", source: COVERAGE_SOURCE, paint: { "fill-color": "#0089DD", "fill-opacity": 0.14 } });
    map.addLayer({ id: COVERAGE_LINE_LAYER, type: "line", source: COVERAGE_SOURCE, paint: { "line-color": "#0079C6", "line-width": 1.5, "line-dasharray": [2, 2] } });
  }, [coverage, status]);

  useEffect(() => {
    const map = mapRef.current;
    if (!map || status !== "ready" || !trajectory) return;
    const data = trajectoryCollection(trajectory);
    const existing = map.getSource(TRAJECTORY_SOURCE) as GeoJSONSource | undefined;
    if (existing) {
      existing.setData(data);
      return;
    }
    map.addSource(TRAJECTORY_SOURCE, { type: "geojson", data });
    map.addLayer({
      id: TRAJECTORY_LAYER, type: "line", source: TRAJECTORY_SOURCE,
      layout: { "line-cap": "round", "line-join": "round" },
      paint: { "line-color": "#0068AF", "line-width": 3, "line-opacity": 0.85 },
    });
  }, [trajectory, status]);

  useEffect(() => {
    const map = mapRef.current;
    if (!map || status !== "ready" || !events) return;
    const data = eventCollection(events, selectedEventId);
    const existing = map.getSource(EVENT_SOURCE) as GeoJSONSource | undefined;
    if (existing) {
      existing.setData(data);
      return;
    }
    map.addSource(EVENT_SOURCE, { type: "geojson", data });
    map.addLayer({
      id: EVENT_SELECTED_LAYER, type: "circle", source: EVENT_SOURCE, filter: ["==", ["get", "selected"], true],
      paint: { "circle-radius": 14, "circle-color": "#22A4FF", "circle-opacity": 0.45 },
    });
    map.addLayer({
      id: EVENT_LAYER, type: "circle", source: EVENT_SOURCE,
      paint: { "circle-radius": 5, "circle-color": "#0068AF", "circle-stroke-color": "#ffffff", "circle-stroke-width": 1.5 },
    });
    map.on("click", EVENT_LAYER, (event: MapLayerMouseEvent) => {
      const id = event.features?.[0]?.properties?.id;
      if (typeof id === "string") onSelectEventRef.current?.(id);
    });
  }, [events, selectedEventId, status]);

  // HTML label overlay: cell / LAC / stay-order labels without any font or glyph request.
  useEffect(() => {
    const map = mapRef.current;
    if (!map || status !== "ready" || typeof map.project !== "function") return undefined;
    const list = labels ?? [];
    const update = () => {
      const placed: Array<{ x: number; y: number; kind: string }> = [];
      const next: Overlay[] = [];
      for (const l of list) {
        if (!finite(l.latitude, l.longitude)) continue;
        const p = map.project([l.longitude, l.latitude]);
        const kind = l.kind ?? "tower";
        // declutter: a label is skipped when another label of the same kind is just next to it
        if (placed.some((q) => q.kind === kind && Math.abs(q.x - p.x) < (kind === "stay" ? 22 : 64) && Math.abs(q.y - p.y) < (kind === "stay" ? 22 : 16))) continue;
        placed.push({ x: p.x, y: p.y, kind });
        next.push({ id: l.id, x: Math.round(p.x), y: Math.round(p.y), text: l.text, kind: l.kind ?? "tower" });
      }
      setOverlays(next);
    };
    update();
    map.on("move", update);
    map.on("resize", update);
    return () => {
      map.off?.("move", update);
      map.off?.("resize", update);
    };
  }, [labels, status]);

  useEffect(() => {
    const map = mapRef.current;
    if (!map || status !== "ready" || !outline) return;
    const data = outlineCollection(outline);
    const existing = map.getSource(OUTLINE_SOURCE) as GeoJSONSource | undefined;
    if (existing) {
      existing.setData(data);
      return;
    }
    map.addSource(OUTLINE_SOURCE, { type: "geojson", data });
    map.addLayer({
      id: OUTLINE_LINE_LAYER,
      type: "line",
      source: OUTLINE_SOURCE,
      filter: ["==", ["geometry-type"], "LineString"],
      paint: { "line-color": "#0068AF", "line-width": 2 },
    });
    map.addLayer({
      id: OUTLINE_VERTEX_LAYER,
      type: "circle",
      source: OUTLINE_SOURCE,
      filter: ["==", ["geometry-type"], "Point"],
      paint: { "circle-radius": 4, "circle-color": "#0068AF" },
    });
  }, [outline, status]);

  return (
    <section className="map-shell" data-map-status={status} data-basemap={osm ? "osm" : demo ? "demo" : MAP_CONFIG.status}>
      <ApproximateLocationNotice />
      <div className={`map-frame${size === "large" ? " map-large" : ""}`}>
        {osm && (
          <div className="map-demo-banner map-badge" role="note" data-open-map="osm" title={OSM_DETAIL}>
            <strong>{OSM_LABEL}</strong>
          </div>
        )}
        {demo && !osm && (
          <div className="map-demo-banner" role="note" data-demo-map="india">
            <strong>{DEMO_MAP_LABEL}</strong>
            <span>{DEMO_MAP_DETAIL}</span>
          </div>
        )}
        <div ref={container} className="map-canvas" aria-label={osm ? "Real map (OpenStreetMap, not for court evidence)" : demo ? "DEMO map (synthetic reference grid, not for court evidence)" : MAP_CONFIG.status === "configured" ? "Map (approved provider style)" : "Offline map (no map data loaded)"} />
        <div className="map-overlay" aria-hidden="true">
          {overlays.map((o) => (
            <span key={o.id} className={`map-label map-label-${o.kind}`} style={{ transform: `translate(${o.x}px, ${o.y}px)` }}>
              {o.text}
            </span>
          ))}
        </div>
      </div>
      <p className="hint" data-section="basemap-source">
        {osm
          ? "Map © OpenStreetMap contributors (ODbL)."
          : demo
          ? "Base map source is not configured. Showing a DEMO synthetic reference grid (local, no external data) – not a real map and not for court evidence."
          : MAP_CONFIG.status === "configured"
          ? `Base map: ${MAP_CONFIG.attribution} · dataset ${MAP_CONFIG.datasetVersion}`
          : MAP_CONFIG.status === "rejected"
            ? `Base map: none – provider configuration rejected (${MAP_CONFIG.reason})`
            : "Base map source is not configured – tower points only, no boundaries."}
      </p>
      {openTowers && openTowers.length > 0 && (
        <p className="hint" data-hint="open-towers">{OPEN_TOWER_DETAIL}</p>
      )}
      {status !== "ready" && <p className="map-status">{STATUS_TEXT[status]}</p>}
      {points && points.length > 0 && (
        <p className="hint" data-hint="clusters">
          Nearby sites are grouped on the map at low zoom (click a group to zoom in); the table lists every site.
        </p>
      )}
    </section>
  );
}
