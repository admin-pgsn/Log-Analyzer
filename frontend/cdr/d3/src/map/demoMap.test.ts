import { describe, expect, it } from "vitest";

import { DEMO_INDIA_STYLE, DEMO_MAP_LABEL, demoMapActive, demoMapRequested } from "./demoMap";

describe("India DEMO map background", () => {
  it("is opt-in: off by default, on for ?demo_map=india or the build flag", () => {
    expect(demoMapRequested("", undefined)).toBe(false);
    expect(demoMapRequested("?demo_map=nepal", undefined)).toBe(false);
    expect(demoMapRequested("?demo_map=india", undefined)).toBe(true);
    expect(demoMapRequested("", "india")).toBe(true);
    expect(demoMapActive()).toBe(false); // jsdom page has no ?demo_map
  });

  it("is labelled as a demo that is not court evidence", () => {
    expect(DEMO_MAP_LABEL).toBe("DEMO MAP – NOT FOR COURT EVIDENCE");
  });

  it("uses only local synthetic data: no url, tiles, glyphs, sprite or key", () => {
    const json = JSON.stringify(DEMO_INDIA_STYLE);
    expect(json).not.toMatch(/https?:|\/\/|glyphs|sprite|tiles|key|token/i);
    expect(Object.keys(DEMO_INDIA_STYLE.sources)).toEqual(["demo-grid"]);
    const grid = DEMO_INDIA_STYLE.sources["demo-grid"] as { data: { features: Array<{ geometry: { type: string } }> } };
    expect(grid.data.features.length).toBeGreaterThan(0);
    expect(grid.data.features.every((f) => f.geometry.type === "LineString")).toBe(true); // lines of a grid only, no polygons
  });
});
