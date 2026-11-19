import { describe, expect, it, vi } from "vitest";

import { apiGet, type FetchLike } from "./client";
import { fetchDataMode, HEALTH_PATH } from "./health";

function responder(status: number, headers: Record<string, string> = {}): FetchLike {
  return vi.fn(async () => new Response("{}", { status, headers }));
}

describe("apiGet", () => {
  it("sends a same-origin GET without any credential header", async () => {
    const fetchImpl = responder(200);
    await apiGet(HEALTH_PATH, { fetchImpl });
    const [url, init] = (fetchImpl as ReturnType<typeof vi.fn>).mock.calls[0];
    expect(url).toBe("/api/cdr/d3/health");
    const headerNames = Object.keys(init.headers as Record<string, string>).map((h) =>
      h.toLowerCase(),
    );
    expect(headerNames).toEqual(["accept"]);
    expect(init).toMatchObject({
      method: "GET",
      credentials: "same-origin",
      cache: "no-store",
      redirect: "error",
    });
  });

  it.each(["https://example.org/api/x", "//evil/api", "/other", "/api/../x", "/api//x"])(
    "refuses %s",
    async (path) => {
      await expect(apiGet(path, { fetchImpl: responder(200) })).rejects.toThrow();
    },
  );
});

describe("fetchDataMode", () => {
  it("SAMPLE-D3-v1 header -> sample", async () => {
    expect(await fetchDataMode(responder(200, { "X-D3-Data-Mode": "SAMPLE-D3-v1" }))).toBe(
      "sample",
    );
  });

  it("no header -> not reported (never assumed to be real data)", async () => {
    expect(await fetchDataMode(responder(200))).toBe("not-reported");
  });

  it("another value -> unknown", async () => {
    expect(await fetchDataMode(responder(200, { "X-D3-Data-Mode": "PRODUCTION" }))).toBe(
      "unknown",
    );
  });

  it.each([502, 503, 404])("HTTP %s -> unavailable", async (status) => {
    expect(await fetchDataMode(responder(status, { "X-D3-Data-Mode": "SAMPLE-D3-v1" }))).toBe(
      "unavailable",
    );
  });

  it("network error -> unavailable", async () => {
    const failing: FetchLike = async () => {
      throw new TypeError("network");
    };
    expect(await fetchDataMode(failing)).toBe("unavailable");
  });
});

describe("safeIssues error code", () => {
  it("keeps only fixed upper-case error codes", async () => {
    const { safeIssues } = await import("./request");
    expect(safeIssues({ error: { code: "CASE_ACCESS_DENIED", details: [] } }).code).toBe("CASE_ACCESS_DENIED");
    expect(safeIssues({ error: { code: "free text 9841000001", details: [] } }).code).toBeNull();
    expect(safeIssues({}).code).toBeNull();
  });
});
