import type { StyleSpecification } from "maplibre-gl";

/**
 * Local EMPTY map style (Phase 0 Step 9): no sources, no glyphs, no sprite, no external URL.
 * Map data (PMTiles, glyphs, boundaries) waits for decision DR-17; until then the map shell
 * makes no map-data request at all.
 */
export const EMPTY_STYLE: StyleSpecification = {
  version: 8,
  name: "d3-offline-empty",
  sources: {},
  layers: [{ id: "background", type: "background", paint: { "background-color": "#e8edf2" } }],
};

/** Approximate centre of Nepal (display only). */
export const NEPAL_CENTER: [number, number] = [84.1, 28.4];

/** Approximate centre of India (display only; no base-map data is implied). */
export const INDIA_CENTER: [number, number] = [79.0, 22.5];

/**
 * Initial map centre for the tower profile (Phase 2D): `VITE_D3_TOWER_PROFILE=india` selects India,
 * anything else keeps Nepal (default, unchanged). Markers still fit the bounds of the located
 * towers; this only sets the view before any tower is shown.
 */
export function defaultMapCenter(profile: unknown = (import.meta.env as Record<string, unknown>).VITE_D3_TOWER_PROFILE): [number, number] {
  return profile === "india" ? INDIA_CENTER : NEPAL_CENTER;
}
