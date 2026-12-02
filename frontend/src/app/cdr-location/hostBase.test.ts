// CDR-HOST: base-path helpers and proxy path helpers (at Vite base "/" everything is unchanged).
import { describe, expect, it } from "vitest";

import { d1Api, d2Api } from "../../api/cdr-location/client";
import { appPath, BASE_PATH, casePath, stripBase } from "./routes";

describe("host base path (site-root build)", () => {
  it("is empty and leaves hrefs and pathnames unchanged", () => {
    expect(BASE_PATH).toBe("");
    expect(appPath("/towers")).toBe("/towers");
    expect(casePath("C1", "map")).toBe("/cases/C1/map");
    expect(stripBase("/cases/C1/map")).toBe("/cases/C1/map");
  });
  it("does not rewrite D1/D2 paths unless VITE_CDR_PROXY=1", () => {
    expect(d2Api("/api/cdr/analytics/top-contacts?case_id=C1")).toBe("/api/cdr/analytics/top-contacts?case_id=C1");
    expect(d1Api("/api/source-files/x/verify-integrity")).toBe("/api/source-files/x/verify-integrity");
  });
});
