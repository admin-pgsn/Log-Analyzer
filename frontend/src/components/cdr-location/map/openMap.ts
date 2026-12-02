import type { StyleSpecification } from "maplibre-gl";

/**
 * OPT-IN real-geography base map and open cell-tower layer (Map & Location only).
 *
 * Off by default: the control panel exists only in a build made with `VITE_D3_OPEN_MAP=on`. Nothing is requested until the
 * investigator ticks "Show real map": the base map is then loaded from the public OpenStreetMap tile server (internet access
 * needed; the production CSP must allow it, see docs/FRONTEND_INTEGRATION.md). The open tower layer never touches the network:
 * the investigator picks a LOCAL OpenCellID / Mozilla Location Services CSV file and it is read in the browser only
 * (not uploaded, not stored, not sent to the API). Open data are crowd-sourced and approximate: never court evidence.
 */
export const OSM_LABEL = "REAL MAP (OpenStreetMap) – NOT FOR COURT EVIDENCE";
export const OSM_DETAIL =
  "Base map © OpenStreetMap contributors (ODbL). Tower sites are approximate; sites from the tower register may be synthetic demo data.";
export const OPEN_TOWER_DETAIL =
  "Orange points: open crowd-sourced tower data from a local file (OpenCellID / Mozilla). Approximate and unverified; not court evidence.";

export const MAX_OPEN_FILE_BYTES = 150 * 1024 * 1024;
export const MAX_OPEN_TOWERS = 50_000;

export const OSM_STYLE: StyleSpecification = {
  version: 8,
  name: "d3-openstreetmap-raster",
  sources: {
    osm: {
      type: "raster",
      tiles: ["https://tile.openstreetmap.org/{z}/{x}/{y}.png"],
      tileSize: 256,
      maxzoom: 19,
      attribution: "© OpenStreetMap contributors",
    },
  },
  layers: [{ id: "osm-tiles", type: "raster", source: "osm" }],
};

export type OpenTower = { id: string; latitude: number; longitude: number; radio: string; mcc: string; net: string };
export type OpenTowerParse = { towers: OpenTower[]; rows: number; kept: number; skipped: number; capped: boolean };

export function openMapEnabled(env: unknown = (import.meta.env as Record<string, unknown>).VITE_D3_OPEN_MAP): boolean {
  return env === "on";
}

/**
 * Real map as the STARTING state of Map & Location: build flag `VITE_D3_OSM_DEFAULT=on` (needs the open-map build flag too).
 * The investigator can still untick "Show real map" to return to the offline grid. Without the flag nothing changes.
 */
export function osmByDefault(
  flag: unknown = (import.meta.env as Record<string, unknown>).VITE_D3_OSM_DEFAULT,
  enabled: boolean = openMapEnabled(),
): boolean {
  return enabled && flag === "on";
}

/** MCCs shown for the active tower profile (India 404/405); `null` = no MCC filter. */
export function profileMccs(profile: unknown = (import.meta.env as Record<string, unknown>).VITE_D3_TOWER_PROFILE): Set<string> | null {
  return String(profile ?? "").toLowerCase() === "india" ? new Set(["404", "405"]) : null;
}

/**
 * Parse an OpenCellID / MLS CSV: radio,mcc,net,area,cell,unit,lon,lat,range,samples,... (header optional).
 * Rows with a bad coordinate or an MCC outside `mccs` are skipped; at most `limit` are kept.
 */
export function parseOpenCellCsv(text: string, mccs: Set<string> | null, limit: number = MAX_OPEN_TOWERS): OpenTowerParse {
  const towers: OpenTower[] = [];
  let rows = 0;
  let skipped = 0;
  let capped = false;
  let first = true;
  let start = 0;
  const n = text.length;
  while (start < n) {
    let end = text.indexOf("\n", start);
    if (end < 0) end = n;
    const line = text.slice(start, end).replace(/\r$/, "").trim();
    start = end + 1;
    if (!line) continue;
    const f = line.split(",");
    if (first) {
      first = false;
      if (/^radio$/i.test(f[0].trim())) continue; // header row
    }
    rows += 1;
    if (f.length < 8) { skipped += 1; continue; }
    const mcc = f[1].trim();
    const lon = Number(f[6]);
    const lat = Number(f[7]);
    if (!/^\d{3}$/.test(mcc) || (mccs && !mccs.has(mcc)) || !Number.isFinite(lat) || !Number.isFinite(lon)
      || Math.abs(lat) > 90 || Math.abs(lon) > 180 || (lat === 0 && lon === 0)) { skipped += 1; continue; }
    if (towers.length >= limit) { capped = true; continue; }
    towers.push({ id: `${f[0].trim()}:${mcc}-${f[2].trim()}:${f[3].trim()}:${f[4].trim()}`, latitude: lat, longitude: lon, radio: f[0].trim(), mcc, net: f[2].trim() });
  }
  return { towers, rows, kept: towers.length, skipped, capped };
}

/** Read a chosen local file as text; .gz is decompressed in the browser. */
export async function readOpenTowerFile(file: File): Promise<string> {
  if (file.size > MAX_OPEN_FILE_BYTES) throw new Error("The file is larger than 150 MB: use a single-country file (for example MCC 404 or 405).");
  if (/\.gz$/i.test(file.name)) {
    if (typeof DecompressionStream === "undefined") throw new Error("This browser cannot open .gz files: unzip the file first.");
    return new Response(file.stream().pipeThrough(new DecompressionStream("gzip"))).text();
  }
  return file.text();
}
