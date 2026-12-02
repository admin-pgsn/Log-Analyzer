import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";

import { sharedTowers } from "../../pages/cdr-location/CoLocationScreen";
import { locationStatusLabel } from "./format";
import { OverlapTimeline, projectSites, SiteScatter, TowerStrip, towerStops } from "./AnalysisParts";

afterEach(cleanup);

describe("tower movement strip", () => {
  const ev = (id: string, at: string, site: string | null) => ({
    record_id: id, event_start: at, location_status: site ? "located" : "unlocated", tower: site ? { site_name: site, logical_key: `4G:001-01:ECI=${site}` } : null,
  });
  it("merges consecutive events at one tower and never places an unlocated event", () => {
    const stops = towerStops([ev("1", "2026-10-01T09:00:00", "A"), ev("2", "2026-10-01T09:10:00", "A"), ev("3", "2026-10-01T10:00:00", null), ev("4", "2026-10-01T11:00:00", "B")]);
    expect(stops.map((s) => [s.label, s.count, s.located])).toEqual([["A", 2, true], ["no location", 1, false], ["B", 1, true]]);
    render(<TowerStrip stops={stops} />);
    expect(screen.getByLabelText("Tower movement strip").children).toHaveLength(3);
  });
});

describe("shared tower map", () => {
  it("scales sites into the drawing box without leaving it and draws nothing for no site", () => {
    const pts = projectSites([
      { id: "a", latitude: 27.7172, longitude: 85.324, label: "A" },
      { id: "b", latitude: 27.6588, longitude: 85.3247, label: "C" },
      { id: "c", latitude: 27.671, longitude: 85.4298, label: "B" },
    ]);
    expect(pts).toHaveLength(3);
    for (const p of pts) {
      expect(p.x).toBeGreaterThanOrEqual(0);
      expect(p.x).toBeLessThanOrEqual(640);
      expect(p.y).toBeGreaterThanOrEqual(0);
      expect(p.y).toBeLessThanOrEqual(340);
    }
    expect(pts[0].y).toBeLessThan(pts[1].y);  // north is up
    expect(projectSites([])).toEqual([]);
    const { container } = render(<SiteScatter sites={[]} caption="x" />);
    expect(container.querySelector("svg")).toBeNull();
  });
});

describe("overlap timeline and shared towers", () => {
  it("joins each occasion's two records and states the gap returned by the API", () => {
    const { container } = render(<OverlapTimeline rows={[{ key: "k", a: "2026-10-01T09:00:00+05:45", b: "2026-10-01T09:20:00+05:45", delta: 1200 }]} labels={["Subject A", "Subject B"]} />);
    expect(container.querySelectorAll("circle")).toHaveLength(2);
    expect(screen.getByText("1200 s apart")).toBeTruthy();
  });
  it("groups occasions by tower and keeps the smallest and largest gap", () => {
    const t = sharedTowers([
      { key: "s1", site: { site_name: "A", latitude: 1, longitude: 2 }, a: { time: "2026-01-01T08:00:00" }, b: { time: "2026-01-01T08:04:00" }, delta_seconds: 240 },
      { key: "s1", site: { site_name: "A", latitude: 1, longitude: 2 }, a: { time: "2026-01-01T09:00:00" }, b: { time: "2026-01-01T09:01:00" }, delta_seconds: 60 },
      { key: "s2", site: { site_name: "B" }, a: { time: "2026-01-01T10:00:00" }, b: { time: "2026-01-01T10:02:00" }, delta_seconds: 120 },
    ]);
    expect(t.map((x) => [x.name, x.occasions, x.minDelta, x.maxDelta])).toEqual([["A", 2, 60, 240], ["B", 1, 120, 120]]);
    expect(t[0].first).toBe("2026-01-01T08:00:00");
    expect(t[0].last).toBe("2026-01-01T09:01:00");
  });
});

describe("clearer wording (2026-11-18)", () => {
  it("labels an event whose cell belongs to the other party as not attributed, not as not located", () => {
    expect(locationStatusLabel("located")).toBe("Located");
    expect(locationStatusLabel("unlocated")).toBe("Not located");
    expect(locationStatusLabel("not_attributed")).toBe("Not attributed to this number");
    expect(locationStatusLabel("attribution_unresolved")).toBe("Not attributed (cell owner not stated)");
    const stops = towerStops([
      { record_id: "1", event_start: "2026-10-01T09:00:00", location_status: "not_attributed", tower: null },
      { record_id: "2", event_start: "2026-10-01T10:00:00", location_status: "unlocated", tower: null },
    ]);
    expect(stops.map((s) => s.label)).toEqual(["not attributed", "no location"]);
  });

  it("names the cell of each shared tower when the match is by cell, and not when it is by site", () => {
    const occ = (key: string, match: string) => ({ key, match, site: { latitude: 1, longitude: 2, site_name: "TEST-DEL-02" }, a: { time: "2026-06-02T08:55:00+05:30" }, b: { time: "2026-06-02T08:50:00+05:30" }, delta_seconds: 300 });
    const byCell = sharedTowers([occ("4G:404-10:ECI=9202", "cell"), occ("4G:404-10:ECI=9203", "cell")]);
    expect(byCell.map((t) => [t.name, t.cell])).toEqual([["TEST-DEL-02", "ECI 9202"], ["TEST-DEL-02", "ECI 9203"]]);
    expect(sharedTowers([occ("1,2", "site")])[0].cell).toBeUndefined();
  });
});
