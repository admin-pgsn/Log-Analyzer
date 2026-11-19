import { describe, expect, it } from "vitest";

import { OSM_STYLE, openMapEnabled, osmByDefault, parseOpenCellCsv, profileMccs } from "./openMap";

const CSV = [
  "radio,mcc,net,area,cell,unit,lon,lat,range,samples,changeable,created,updated,averageSignal",
  "LTE,404,10,1101,5001,0,77.2,28.6,1000,5,1,1,1,0",
  "GSM,405,25,3001,1389,0,88.36,22.57,1000,5,1,1,1,0",
  "GSM,429,01,100,200,0,85.3,27.7,1000,5,1,1,1,0",
  "GSM,404,10,1,2,0,200,28.6,1,1,1,1,1,0",
  "bad,row",
  "",
].join("\r\n");

describe("open tower file (OpenCellID CSV)", () => {
  it("keeps only the profile MCCs and valid coordinates", () => {
    const r = parseOpenCellCsv(CSV, profileMccs("india"));
    expect(r.kept).toBe(2);
    expect(r.towers.map((t) => t.mcc)).toEqual(["404", "405"]);
    expect(r.rows).toBe(5);
    expect(r.skipped).toBe(3);
    expect(r.towers[0]).toMatchObject({ latitude: 28.6, longitude: 77.2, radio: "LTE" });
  });
  it("shows every MCC when the profile has no filter, honours the limit and works without a header", () => {
    expect(profileMccs("nepal")).toBeNull();
    expect(parseOpenCellCsv(CSV, null).kept).toBe(3);
    const capped = parseOpenCellCsv(CSV.split("\r\n").slice(1).join("\n"), null, 1);
    expect(capped.kept).toBe(1);
    expect(capped.capped).toBe(true);
  });
  it("is opt-in and the real map is a separate OSM raster style", () => {
    expect(openMapEnabled(undefined)).toBe(false);
    expect(openMapEnabled("on")).toBe(true);
    expect(Object.keys(OSM_STYLE.sources)).toEqual(["osm"]);
  });
  it("starts on the real map only when the default flag AND the open-map build are on", () => {
    expect(osmByDefault(undefined, true)).toBe(false);
    expect(osmByDefault("on", false)).toBe(false);
    expect(osmByDefault("off", true)).toBe(false);
    expect(osmByDefault("on", true)).toBe(true);
  });
});
