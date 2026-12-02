/** Test-only helpers: a routed fake `fetch` that records every call. Never imported by the app. */
import { fireEvent, screen } from "@testing-library/react";

import type { FetchLike } from "../../api/cdr-location/client";

export type RecordedCall = { url: string; method: string; body: string | null; headers: Record<string, string> };

export type MockRoute = {
  match: RegExp;
  method?: "GET" | "POST";
  status?: number;
  body?: unknown;
  /** Never resolves (loading state). */
  pending?: boolean;
  /** Raw (non-JSON) response body, e.g. for a binary export. */
  raw?: string;
};

export function mockApi(routes: MockRoute[]) {
  const calls: RecordedCall[] = [];
  const fetchImpl: FetchLike = async (url, init) => {
    const headers = Object.fromEntries(
      Object.entries((init.headers ?? {}) as Record<string, string>).map(([k, v]) => [k.toLowerCase(), v]),
    );
    const body = typeof init.body === "string" ? init.body : init.body ? "[binary]" : null;
    const method = init.method ?? "GET";
    calls.push({ url, method, body, headers });
    const route = routes.find((r) => r.match.test(url) && (!r.method || r.method === method));
    if (!route) {
      return new Response(JSON.stringify(errorBody("NOT_FOUND")), { status: 404 });
    }
    if (route.pending) return new Promise<Response>(() => undefined);
    if (route.raw) return new Response(route.raw, { status: route.status ?? 200 });
    return new Response(JSON.stringify(route.body ?? {}), {
      status: route.status ?? 200,
      headers: { "Content-Type": "application/json" },
    });
  };
  return { fetchImpl, calls };
}

export function errorBody(code: string, details: unknown[] = []) {
  return { error: { code, message: "Fixed server message.", details, request_id: "req-123" } };
}

export function envelope(data: unknown, meta: Record<string, unknown> = {}, page?: unknown) {
  return {
    data,
    meta: { case_id: "SAMPLE-CASE-001", generated_at: "2026-11-08T10:00:00+00:00", ...meta },
    ...(page ? { page } : {}),
  };
}

export const LOCATION_META = {
  location_precision: "approximate_tower_based",
  notice: "Locations are serving-tower sites, not device positions. Tower-based location is approximate.",
};

export const IDENTIFIERS = ["9841000001", "9841000002", "356938035643809"];

export function fillPeriod() {
  fireEvent.change(screen.getByLabelText("From"), { target: { value: "2026-01-01T00:00" } });
  fireEvent.change(screen.getByLabelText("To"), { target: { value: "2026-01-02T00:00" } });
}

export function fillIdentifiers(values: string[]) {
  values.forEach((value, index) => {
    const label = `Identifier ${index + 1}`;
    if (!screen.queryByLabelText(label)) fireEvent.click(screen.getByText("Add identifier"));
    fireEvent.change(screen.getByLabelText(label), { target: { value } });
  });
}

/** Assert that no identifier appears anywhere in the URLs, while the POST bodies carry them. */
export function expectIdentifiersOnlyInBody(calls: RecordedCall[], values: string[]) {
  const posts = calls.filter((c) => c.method === "POST");
  if (!posts.length) throw new Error("expected a POST call");
  for (const call of calls) {
    for (const value of values) {
      if (call.url.includes(value)) throw new Error("identifier found in a URL");
    }
    if (Object.keys(call.headers).some((h) => h === "authorization" || h === "cookie")) {
      throw new Error("credential header sent");
    }
  }
  const allBodies = posts.map((c) => c.body ?? "").join("\n");
  for (const value of values) {
    if (!allBodies.includes(value)) throw new Error("identifier missing from the POST body");
  }
  if (window.localStorage.length || window.sessionStorage.length) throw new Error("storage was written");
  if (window.location.hash || window.location.search) throw new Error("URL state was written");
}
