/**
 * Data mode from the existing, documented health endpoint (Phase 0 Step 9).
 *
 * `GET /api/cdr/d3/health` is public. Outside production the backend adds the documented
 * header `X-D3-Data-Mode: SAMPLE-D3-v1` (backend/app/api/middleware.py, API_DOCUMENTATION
 * section 1). No new header or contract is introduced here.
 */
import { apiGet, type FetchLike } from "./client";

export const HEALTH_PATH = "/api/cdr/d3/health";
export const DATA_MODE_HEADER = "X-D3-Data-Mode";
export const SAMPLE_DATA_MODE = "SAMPLE-D3-v1";

/** "not-reported": the API answered without the header - never interpreted as "real data". */
export type DataMode = "sample" | "not-reported" | "unknown" | "unavailable";

export async function fetchDataMode(fetchImpl?: FetchLike): Promise<DataMode> {
  try {
    const response = await apiGet(HEALTH_PATH, { fetchImpl });
    if (!response.ok) {
      return "unavailable";
    }
    const value = response.headers.get(DATA_MODE_HEADER);
    if (value === null) {
      return "not-reported";
    }
    return value === SAMPLE_DATA_MODE ? "sample" : "unknown";
  } catch {
    return "unavailable";
  }
}
