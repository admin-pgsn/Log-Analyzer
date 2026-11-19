import { describe, expect, it } from "vitest";

import { defaultMapCenter, INDIA_CENTER, NEPAL_CENTER } from "./emptyStyle";

describe("default map centre follows the tower profile (Phase 2D)", () => {
  it("keeps Nepal unless the India profile is selected", () => {
    expect(defaultMapCenter(undefined)).toEqual(NEPAL_CENTER);
    expect(defaultMapCenter("nepal")).toEqual(NEPAL_CENTER);
    expect(defaultMapCenter("atlantis")).toEqual(NEPAL_CENTER);
    expect(defaultMapCenter("india")).toEqual(INDIA_CENTER);
  });

  it("India centre is a plausible [lon, lat] inside India", () => {
    const [lon, lat] = INDIA_CENTER;
    expect(lat).toBeGreaterThan(6);
    expect(lat).toBeLessThan(37.5);
    expect(lon).toBeGreaterThan(68);
    expect(lon).toBeLessThan(97.5);
  });
});
