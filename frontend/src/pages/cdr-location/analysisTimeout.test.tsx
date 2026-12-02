/**
 * Regression (live E2E 2026-11-08): analysis / location queries used the 5 s client default and
 * were aborted when the local API took longer (observed 6.7 s); they now use ANALYSIS_TIMEOUT_MS
 * (60 s, as finding creation already did). A request that answers after 30 s must still render.
 */
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { ANALYSIS_TIMEOUT_MS, DEFAULT_TIMEOUT_MS, type FetchLike } from "../../api/cdr-location/client";
import { envelope, fillIdentifiers, fillPeriod, IDENTIFIERS, LOCATION_META } from "../../test/cdr-location/mockApi";
import { CommonTowersScreen } from "./CommonTowersScreen";
import { GeoSearchScreen } from "./GeoSearchScreen";

afterEach(() => {
  cleanup();
  vi.useRealTimers();
});

function slowFetch(body: unknown) {
  let finish: () => void = () => undefined;
  const fetchImpl: FetchLike = (_url, init) =>
    new Promise<Response>((resolve, reject) => {
      finish = () => resolve(new Response(JSON.stringify(body), { status: 200, headers: { "Content-Type": "application/json" } }));
      init.signal?.addEventListener("abort", () => reject(new DOMException("aborted", "AbortError")));
    });
  return { fetchImpl, finish: () => finish() };
}

describe("analysis queries are not aborted by the 5 s default", () => {
  it("uses a longer limit than the default", () => {
    expect(ANALYSIS_TIMEOUT_MS).toBeGreaterThan(DEFAULT_TIMEOUT_MS);
    expect(ANALYSIS_TIMEOUT_MS).toBe(60_000);
  });

  it("common towers: a 30 s answer still renders", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const api = slowFetch(envelope({ results: [], records_considered: 0, limitations: [] }, LOCATION_META));
    render(<CommonTowersScreen caseId="SAMPLE-CASE-001" fetchImpl={api.fetchImpl} />);
    fillPeriod();
    fillIdentifiers([IDENTIFIERS[0], IDENTIFIERS[1]]);
    fireEvent.click(screen.getByRole("button", { name: "Find common towers" }));
    await vi.advanceTimersByTimeAsync(30_000);
    expect(screen.queryByText("The request timed out.")).toBeNull();
    api.finish();
    expect(await screen.findByText(/No tower or site was shared/)).toBeTruthy();
  });

  it("geographic search: a 30 s answer still renders", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const api = slowFetch(envelope([], { ...LOCATION_META, towers_in_area: 0, total: 0 }, { limit: 100, next_cursor: null }));
    render(<GeoSearchScreen caseId="SAMPLE-CASE-001" fetchImpl={api.fetchImpl} />);
    fillPeriod();
    fireEvent.change(screen.getByLabelText("Centre latitude"), { target: { value: "27.7" } });
    fireEvent.change(screen.getByLabelText("Centre longitude"), { target: { value: "85.3" } });
    fireEvent.change(screen.getByLabelText("Radius (km, max 50)"), { target: { value: "2" } });
    fireEvent.click(screen.getByRole("button", { name: "Search area" }));
    await vi.advanceTimersByTimeAsync(30_000);
    expect(screen.queryByText("The request timed out.")).toBeNull();
    api.finish();
    expect(await screen.findByText(/Nothing found in this area/)).toBeTruthy();
  });
});
