import type { StyleSpecification } from "maplibre-gl";

import { MAP_CONFIG } from "./mapConfig";

/**
 * DEMO map background (India). Purely LOCAL and SYNTHETIC: an empty background plus a regular
 * latitude/longitude reference grid generated in code. It contains NO coastline, border, place name,
 * road or any other geographic data, makes no network request (no tiles, glyphs, sprite or URL) and
 * uses no key. It exists only so a demonstration has a visible frame of reference; it must never be
 * read as a real map and is NOT FOR COURT EVIDENCE. A configured approved provider always wins.
 *
 * Opt-in: build-time `VITE_D3_DEMO_MAP=india`, or `?demo_map=india` in the page URL.
 */
export const DEMO_MAP_LABEL = "DEMO MAP – NOT FOR COURT EVIDENCE";
export const DEMO_MAP_DETAIL =
  "Synthetic reference grid only: no coastlines, borders or place names. Tower positions and events are synthetic.";

const GRID_STEP_DEGREES = 5;

function graticule() {
  const features: Array<{ type: "Feature"; properties: Record<string, never>; geometry: { type: "LineString"; coordinates: number[][] } }> = [];
  for (let lat = 0; lat <= 40; lat += GRID_STEP_DEGREES) {
    features.push({ type: "Feature", properties: {}, geometry: { type: "LineString", coordinates: [[60, lat], [105, lat]] } });
  }
  for (let lon = 60; lon <= 105; lon += GRID_STEP_DEGREES) {
    features.push({ type: "Feature", properties: {}, geometry: { type: "LineString", coordinates: [[lon, 0], [lon, 40]] } });
  }
  return { type: "FeatureCollection" as const, features };
}

export const DEMO_INDIA_STYLE: StyleSpecification = {
  version: 8,
  name: "d3-demo-india-synthetic-grid",
  sources: { "demo-grid": { type: "geojson", data: graticule() } },
  layers: [
    { id: "background", type: "background", paint: { "background-color": "#f4f1e8" } },
    { id: "demo-grid-lines", type: "line", source: "demo-grid", paint: { "line-color": "#b9b3a0", "line-width": 1, "line-dasharray": [3, 3] } },
  ],
};

export function demoMapRequested(
  search: string = typeof window === "undefined" ? "" : window.location.search,
  envFlag: unknown = (import.meta.env as Record<string, unknown>).VITE_D3_DEMO_MAP,
): boolean {
  if (envFlag === "india") return true;
  try {
    return new URLSearchParams(search).get("demo_map") === "india";
  } catch {
    return false;
  }
}

/** True only when the demo was requested AND no approved provider style is configured. */
export function demoMapActive(): boolean {
  return MAP_CONFIG.status === "none" && demoMapRequested();
}
