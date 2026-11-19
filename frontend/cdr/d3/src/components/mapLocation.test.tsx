import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";

import { circlePolygon } from "../map/MapShell";
import { apiWarnings, MovementSummary } from "./MovementSummary";
import { parseTowerKey, towerLabel } from "./towerKey";

afterEach(cleanup);

describe("tower key labels", () => {
  it("reads LAC and cell from 2G/3G keys and the ECI from 4G keys", () => {
    expect(parseTowerKey("2G:429-01:LAC=2001:CI=55")).toEqual({ generation: "2G", lac: "2001", cellType: "CI", cell: "55" });
    expect(towerLabel("3G:429-01:LAC=7:CID16=9")).toBe("LAC 7 · CID16 9");
    expect(towerLabel("4G:001-01:ECI=10001")).toBe("ECI 10001");
    expect(parseTowerKey("4G:001-01:ECI=10001")?.lac).toBeNull();
  });
  it("gives no label for an unknown key (nothing is invented)", () => {
    expect(towerLabel("4G|429|01|1|2")).toBeNull();
    expect(towerLabel(undefined)).toBeNull();
  });
});

describe("movement summary", () => {
  const DATA = {
    stays: [
      { site_key: "a", first_seen: "2026-10-01T09:00:00+05:45", last_seen: "2026-10-01T09:30:00+05:45" },
      { site_key: "b", first_seen: "2026-10-01T11:00:00+05:45", last_seen: "2026-10-01T12:00:00+05:45" },
      { site_key: "a", first_seen: "2026-10-01T13:00:00+05:45", last_seen: "2026-10-01T13:10:00+05:45" },
    ],
    segments: [
      { from_stay: 0, to_stay: 1, straight_line_distance_m: 4000, uncertain: false },
      { from_stay: 1, to_stay: 2, straight_line_distance_m: 2500, uncertain: true },
    ],
  };
  it("counts distinct towers, segments, span and straight-line distance", () => {
    render(<MovementSummary data={DATA} />);
    expect(screen.getByText("Towers visited").nextSibling?.textContent).toBe("2");
    expect(screen.getByText("Movement segments").nextSibling?.textContent).toBe("2 (1 uncertain)");
    expect(screen.getByText("6.50 km in total, straight lines")).toBeTruthy();
    expect(screen.getByText("4 h 10 min 0 s")).toBeTruthy();
  });
  it("shows no travel warning unless the API returned one", () => {
    const { container } = render(<MovementSummary data={DATA} />);
    expect(container.querySelector("[data-section='movement-warnings']")).toBeNull();
    expect(apiWarnings(DATA)).toEqual([]);
  });
  it("shows warnings returned by the API (list or segment flag), exactly as returned", () => {
    const data = { ...DATA, warnings: ["Rapid location change between two sites"], segments: [{ from_stay: 0, to_stay: 1, impossible_travel: true }] };
    expect(apiWarnings(data)).toEqual(["Rapid location change between two sites", "Segment 0 → 1: impossible travel"]);
    const { container } = render(<MovementSummary data={data} />);
    expect(container.querySelector("[data-section='movement-warnings']")?.textContent).toContain("Rapid location change between two sites");
  });
});

describe("coverage circle", () => {
  it("is a closed ring of the requested radius around the centre", () => {
    const ring = circlePolygon(27.7, 85.3, 1000);
    expect(ring[0]).toEqual(ring[ring.length - 1]);
    const north = Math.max(...ring.map((p) => p[1]));
    expect(Math.round((north - 27.7) * 111320)).toBeGreaterThanOrEqual(999);
  });
});
