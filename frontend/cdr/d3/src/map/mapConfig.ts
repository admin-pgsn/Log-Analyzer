import type { StyleSpecification } from "maplibre-gl";

import { EMPTY_STYLE } from "./emptyStyle";

/**
 * Base-map provider contract (DR-17). Nothing is assumed: with no configuration the local EMPTY
 * style is used and no map-data request is made. A provider style is accepted ONLY when the
 * deployment sets all three build-time values (no key, token or credential is ever read or sent):
 *   VITE_D3_MAP_STYLE_URL       same-origin absolute path to an approved MapLibre style JSON served by the
 *                               platform (e.g. /map/style.json); no host, no query string, no fragment
 *   VITE_D3_MAP_ATTRIBUTION     attribution / licence text shown in the map legend
 *   VITE_D3_MAP_DATASET_VERSION dataset version recorded with the map (reports cite it)
 * The Nginx CSP is connect-src 'self', so tiles / glyphs must also be same-origin (offline PMTiles).
 */
export type MapConfig =
  | { status: "none"; style: StyleSpecification }
  | { status: "rejected"; style: StyleSpecification; reason: string }
  | { status: "configured"; style: string; attribution: string; datasetVersion: string };

const STYLE_PATH = /^\/[A-Za-z0-9._~-]+(\/[A-Za-z0-9._~-]+)*\.json$/;

export type MapEnv = { styleUrl?: unknown; attribution?: unknown; datasetVersion?: unknown };

export function resolveMapConfig(env: MapEnv): MapConfig {
  const str = (v: unknown) => (typeof v === "string" ? v.trim() : "");
  const url = str(env.styleUrl);
  if (!url) return { status: "none", style: EMPTY_STYLE };
  const reject = (reason: string): MapConfig => ({ status: "rejected", style: EMPTY_STYLE, reason });
  if (!STYLE_PATH.test(url) || url.includes("..")) {
    return reject("Map style URL must be a same-origin absolute path to a .json file (no host, query or credentials).");
  }
  const attribution = str(env.attribution);
  const datasetVersion = str(env.datasetVersion);
  if (!attribution || attribution.length > 200) return reject("Map attribution / licence text is required (max 200 characters).");
  if (!datasetVersion || datasetVersion.length > 64) return reject("Map dataset version is required (max 64 characters).");
  return { status: "configured", style: url, attribution, datasetVersion };
}

// Statically replaced by Vite at build time (the variable names never appear in the production bundle).
export const MAP_CONFIG: MapConfig = resolveMapConfig({
  styleUrl: (import.meta.env as Record<string, unknown>).VITE_D3_MAP_STYLE_URL,
  attribution: (import.meta.env as Record<string, unknown>).VITE_D3_MAP_ATTRIBUTION,
  datasetVersion: (import.meta.env as Record<string, unknown>).VITE_D3_MAP_DATASET_VERSION,
});
