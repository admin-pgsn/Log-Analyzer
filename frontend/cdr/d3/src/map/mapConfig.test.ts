import { describe, expect, it } from "vitest";

import { resolveMapConfig } from "./mapConfig";

const OK = { styleUrl: "/map/style.json", attribution: "Approved dataset (licence X)", datasetVersion: "2026-11" };

describe("resolveMapConfig", () => {
  it("assumes no base map when nothing is configured", () => {
    const c = resolveMapConfig({});
    expect(c.status).toBe("none");
    expect((c.style as { sources: object }).sources).toEqual({});
  });
  it("accepts a same-origin style with attribution and dataset version", () => {
    expect(resolveMapConfig(OK)).toMatchObject({ status: "configured", style: "/map/style.json", datasetVersion: "2026-11" });
  });
  it.each([
    ["external host", { ...OK, styleUrl: "https://tiles.example.com/style.json" }],
    ["protocol-relative", { ...OK, styleUrl: "//tiles.example.com/style.json" }],
    ["api key in query", { ...OK, styleUrl: "/style.json?key=abc" }],
    ["traversal", { ...OK, styleUrl: "/a/../style.json" }],
    ["missing attribution", { ...OK, attribution: "" }],
    ["missing dataset version", { ...OK, datasetVersion: " " }],
  ])("rejects %s and falls back to the empty style", (_n, env) => {
    const c = resolveMapConfig(env);
    expect(c.status).toBe("rejected");
    expect(typeof c.style).toBe("object");
  });
});
