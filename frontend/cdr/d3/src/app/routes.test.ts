import { describe, expect, it } from "vitest";

import { casePath, parseRoute } from "./routes";

describe("parseRoute", () => {
  it.each([
    ["/", { kind: "home" }],
    ["", { kind: "home" }],
    ["/cases/SAMPLE-CASE-001", { kind: "case-overview", caseId: "SAMPLE-CASE-001" }],
    ["/cases/SAMPLE-CASE-001/", { kind: "case-overview", caseId: "SAMPLE-CASE-001" }],
    ["/cases/SAMPLE-CASE-001/map", { kind: "case-map", caseId: "SAMPLE-CASE-001" }],
  ])("%s", (path, expected) => {
    expect(parseRoute(path)).toEqual(expected);
  });

  it.each([
    "/cases",
    "/cases/",
    "/cases/SAMPLE-CASE-001/report",
    "/cases/SAMPLE-CASE-001/map/x",
    "/cases/..%2F..%2Fetc",
    "/cases/%2e%2e",
    "/cases/a..b",
    "/cases/-bad",
    `/cases/${"A".repeat(65)}`,
    "/admin",
  ])("rejects %s", (path) => {
    expect(parseRoute(path)).toEqual({ kind: "not-found" });
  });

  it("builds case paths", () => {
    expect(casePath("SAMPLE-CASE-002")).toBe("/cases/SAMPLE-CASE-002");
    expect(casePath("SAMPLE-CASE-002", "map")).toBe("/cases/SAMPLE-CASE-002/map");
  });
});
