import { describe, expect, it, vi } from "vitest";

import { apiPost, apiPostRaw, type FetchLike } from "./client";
import { callBlob, callJson, kindOfStatus, query, safeIssues } from "./request";

function recorder(status = 200, body: unknown = { data: {} }) {
  return vi.fn<FetchLike>(async () => new Response(JSON.stringify(body), { status }));
}

function headerNames(init: RequestInit): string[] {
  return Object.keys(init.headers as Record<string, string>)
    .map((h) => h.toLowerCase())
    .sort();
}

describe("apiPost", () => {
  it("sends JSON same-origin without any credential header", async () => {
    const fetchImpl = recorder();
    await apiPost("/api/cdr/cases/C-1/locations/timeline", { entity: { kind: "msisdn", value: "9841000001" } }, { fetchImpl });
    const [url, init] = fetchImpl.mock.calls[0];
    expect(url).toBe("/api/cdr/cases/C-1/locations/timeline");
    expect(url).not.toContain("9841000001");
    expect(headerNames(init)).toEqual(["accept", "content-type"]);
    expect((init.headers as Record<string, string>)["Content-Type"]).toBe("application/json");
    expect(init).toMatchObject({ method: "POST", credentials: "same-origin", cache: "no-store", redirect: "error" });
    expect(JSON.parse(String(init.body))).toEqual({ entity: { kind: "msisdn", value: "9841000001" } });
    expect(init.signal).toBeInstanceOf(AbortSignal);
  });

  it.each(["https://example.org/api/x", "//evil/api", "/other", "/api/../x", "/api//x"])("refuses %s", async (path) => {
    const fetchImpl = recorder();
    await expect(apiPost(path, {}, { fetchImpl })).rejects.toThrow();
    expect(fetchImpl).not.toHaveBeenCalled();
  });

  it("aborts after the time limit", async () => {
    const hanging: FetchLike = (_url, init) =>
      new Promise((_resolve, reject) => {
        init.signal?.addEventListener("abort", () => reject(new DOMException("aborted", "AbortError")));
      });
    const result = await callJson({ method: "POST", path: "/api/cdr/x", body: {} }, hanging, 10);
    expect(result).toMatchObject({ ok: false, failure: { kind: "timeout" } });
  });
});

describe("apiPostRaw", () => {
  it("sends the raw body with the given media type and no credential header", async () => {
    const fetchImpl = recorder(202);
    const body = new Blob(["a,b\n1,2\n"], { type: "text/csv" });
    await apiPostRaw("/api/cdr/towers/import?filename=t.csv", body, "text/csv", { fetchImpl });
    const [url, init] = fetchImpl.mock.calls[0];
    expect(url).toBe("/api/cdr/towers/import?filename=t.csv");
    expect(headerNames(init)).toEqual(["accept", "content-type"]);
    expect((init.headers as Record<string, string>)["Content-Type"]).toBe("text/csv");
    expect(init.body).toBe(body);
    expect(init).toMatchObject({ method: "POST", credentials: "same-origin", cache: "no-store", redirect: "error" });
  });

  it("refuses invalid media types and paths", async () => {
    const fetchImpl = recorder();
    await expect(apiPostRaw("/api/cdr/towers/import", "x", "text/csv\r\nX: y", { fetchImpl })).rejects.toThrow();
    await expect(apiPostRaw("//evil/api", "x", "text/csv", { fetchImpl })).rejects.toThrow();
    expect(fetchImpl).not.toHaveBeenCalled();
  });
});

describe("error model", () => {
  it.each([
    [400, "invalid"],
    [401, "unauthenticated"],
    [403, "forbidden"],
    [404, "not-found"],
    [409, "conflict"],
    [413, "too-large"],
    [415, "unsupported"],
    [422, "unprocessable"],
    [503, "unavailable"],
    [500, "unexpected"],
  ])("HTTP %s -> %s", (status, kind) => {
    expect(kindOfStatus(status)).toBe(kind);
  });

  it("keeps only fixed issue codes and field paths, never free text", () => {
    const { issues, requestId } = safeIssues({
      error: {
        code: "VALIDATION_ERROR",
        message: "The request is invalid.",
        details: [
          { issue: "window_out_of_bounds" },
          { field: "entities.0.value", issue: "String should have at most 32 characters" },
          { field: "x", issue: "value 9841000001 is bad" },
        ],
        request_id: "req-abc",
      },
    });
    expect(issues).toEqual(["window_out_of_bounds", "entities.0.value", "x"]);
    expect(requestId).toBe("req-abc");
  });

  it("network failure and non-envelope success responses", async () => {
    const offline: FetchLike = async () => {
      throw new TypeError("offline");
    };
    expect(await callJson({ method: "GET", path: "/api/cdr/x" }, offline)).toMatchObject({ ok: false, failure: { kind: "network" } });
    const html: FetchLike = async () => new Response("<html>", { status: 200 });
    expect(await callJson({ method: "GET", path: "/api/cdr/x" }, html)).toMatchObject({ ok: false, failure: { kind: "bad-response" } });
    const refused = await callJson({ method: "GET", path: "/api/../x" }, recorder());
    expect(refused).toMatchObject({ ok: false, failure: { kind: "unexpected" } });
  });

  it("callBlob returns the body for binary responses and the error model otherwise", async () => {
    const ok: FetchLike = async () => new Response("%PDF", { status: 200, headers: { "Content-Type": "application/pdf" } });
    const result = await callBlob({ method: "POST", path: "/api/cdr/x", body: {} }, ok);
    expect(result.ok).toBe(true);
    const denied: FetchLike = async () => new Response("{}", { status: 403 });
    expect(await callBlob({ method: "POST", path: "/api/cdr/x", body: {} }, denied)).toMatchObject({
      ok: false,
      failure: { kind: "forbidden" },
    });
  });

  it("query() encodes values and skips empty ones", () => {
    expect(query({ a: "x y", b: "", c: null, d: undefined, e: 5, as_of: "2026-01-01T00:00:00+05:45" })).toBe(
      "?a=x%20y&e=5&as_of=2026-01-01T00%3A00%3A00%2B05%3A45",
    );
    expect(query({})).toBe("");
  });
});
