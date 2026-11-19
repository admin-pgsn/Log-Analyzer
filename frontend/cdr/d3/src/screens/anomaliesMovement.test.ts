import { describe, expect, it } from "vitest";

import { movementBody, movementProblem } from "./AnomaliesScreen";

const EMPTY = { speed: "", distance: "", rapid: "", concurrent: "" };

describe("movement thresholds (LA-01 / LA-02 / LA-03)", () => {
  it("sends nothing when the analyst typed nothing, so every movement rule stays pending", () => {
    expect(movementBody(EMPTY)).toEqual({});
    expect(movementProblem(EMPTY)).toBeNull();
  });

  it("sends only the thresholds that were typed, as numbers", () => {
    expect(movementBody({ ...EMPTY, speed: "120", distance: "5.5" })).toEqual({ max_speed_kmh: 120, min_distance_km: 5.5 });
    expect(movementBody({ ...EMPTY, rapid: "300", concurrent: "0" })).toEqual({
      rapid_change_window_seconds: 300,
      concurrent_window_seconds: 0,
    });
  });

  it("never invents a default for a blank or whitespace field", () => {
    expect(movementBody({ ...EMPTY, speed: "   " })).toEqual({});
  });

  it("refuses values outside the allowed ranges and names the field", () => {
    expect(movementProblem({ ...EMPTY, speed: "0" })).toMatch(/faster than/);
    expect(movementProblem({ ...EMPTY, speed: "5000" })).toMatch(/faster than/);
    expect(movementProblem({ ...EMPTY, distance: "-1" })).toMatch(/farther than/);
    expect(movementProblem({ ...EMPTY, rapid: "0" })).toMatch(/Rapid tower change/);
    expect(movementProblem({ ...EMPTY, rapid: "1.5" })).toMatch(/whole number/);
    expect(movementProblem({ ...EMPTY, concurrent: "100000" })).toMatch(/Same number in two places/);
    expect(movementProblem({ ...EMPTY, speed: "abc" })).toMatch(/faster than/);
  });

  it("accepts the boundaries", () => {
    expect(movementProblem({ speed: "0.1", distance: "0", rapid: "1", concurrent: "0" })).toBeNull();
    expect(movementProblem({ speed: "3000", distance: "20000", rapid: "86400", concurrent: "86400" })).toBeNull();
  });
});
