/**
 * B1.3: the tower detail history uses GET /api/cdr/towers/history?logical_key=.
 * Synthetic SAMPLE-D3-v1 tower data only; every API call goes through a routed fake fetch.
 */
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";

import { envelope, errorBody, mockApi, type MockRoute } from "../../test/cdr-location/mockApi";
import { logicalKeyOf, towerHistoryPath, TowersScreen } from "./TowersScreen";

const KEY = "4G|429|01|1001|20001";
const KEY_QUERY = "logical_key=4G%7C429%7C01%7C1001%7C20001";
const V1 = "aaaaaaaa-bbbb-4ccc-8ddd-000000000001";
const V2 = "aaaaaaaa-bbbb-4ccc-8ddd-000000000002";

const OLD = {
  tower_version_id: V1,
  logical_key: KEY,
  network_generation: "4G",
  site_name: "SAMPLE Site Alpha (old)",
  latitude: 27.7,
  longitude: 85.3,
  coordinates_status: "verified",
  verification_status: "verified",
  valid_from: "2025-01-01T00:00:00+05:45",
  valid_to: "2026-01-01T00:00:00+05:45",
  change_type: "new",
};
const CURRENT = {
  ...OLD,
  tower_version_id: V2,
  site_name: "SAMPLE Site Alpha",
  verification_status: "unverified",
  valid_from: "2026-01-01T00:00:00+05:45",
  valid_to: null,
  change_type: "location_changed",
  supersedes_version_id: V1,
};
const LOG_V2 = [{ log_id: 2, old_status: "verified", new_status: "unverified", note: "SAMPLE reopened", actor: "rev-2", recorded_at: "2026-02-01T00:00:00+00:00" }];
const LOG_V1 = [{ log_id: 1, old_status: "unverified", new_status: "verified", note: "SAMPLE site visit", actor: "rev-1", recorded_at: "2025-02-01T00:00:00+00:00" }];

function routes(history: MockRoute, registerRow: Record<string, unknown> = CURRENT): MockRoute[] {
  return [
    history,
    { match: /^\/api\/cdr\/towers\/imports\?/, method: "GET", body: envelope([], {}, { limit: 20, next_cursor: null }) },
    { match: /^\/api\/cdr\/towers\?/, method: "GET", body: envelope([registerRow], {}, { limit: 50, next_cursor: null }) },
    { match: new RegExp(`^/api/cdr/towers/${V1}/verifications$`), method: "GET", body: envelope(LOG_V1) },
    { match: new RegExp(`^/api/cdr/towers/${V2}/verifications$`), method: "GET", body: envelope(LOG_V2) },
    { match: /^\/api\/cdr\/towers\/[^/]+\/history$/, method: "GET", body: envelope([CURRENT]) },
    { match: new RegExp(`^/api/cdr/towers/${V2}$`), method: "GET", body: envelope(CURRENT) },
  ];
}

const byKey = (body: unknown, status?: number): MockRoute => ({
  match: /^\/api\/cdr\/towers\/history\?/,
  method: "GET",
  body,
  status,
});

async function openDetails() {
  fireEvent.click(await screen.findByRole("button", { name: "Tower details" }));
  return screen.findByText("Version history (oldest first)");
}

afterEach(cleanup);

describe("Tower history by logical key (B1.3)", () => {
  it("builds the history path with the encoded logical key", () => {
    expect(towerHistoryPath(KEY)).toBe(`/api/cdr/towers/history?${KEY_QUERY}`);
    expect(towerHistoryPath("a&b=c")).toBe("/api/cdr/towers/history?logical_key=a%26b%3Dc");
    expect(logicalKeyOf([CURRENT], V2)).toBe(KEY);
    expect(logicalKeyOf([CURRENT], V1)).toBeUndefined();
    expect(logicalKeyOf([{ ...CURRENT, logical_key: 42 }], V2)).toBeUndefined();
    expect(logicalKeyOf(null, V2)).toBeUndefined();
  });

  it("requests the history by logical key (not by version id) and renders every version", async () => {
    const api = mockApi(routes(byKey(envelope([OLD, CURRENT]))));
    render(<TowersScreen fetchImpl={api.fetchImpl} />);
    await openDetails();

    const table = await screen.findByRole("table", { name: "Versions of the logical tower" });
    const rows = within(table).getAllByRole("row").slice(1);
    expect(rows).toHaveLength(2);
    expect(rows[0].textContent).toContain("2025-01-01T00:00:00+05:45");
    expect(rows[1].textContent).toContain("location_changed");
    expect(rows[1].getAttribute("aria-current")).toBe("true");
    expect(rows[1].textContent).toContain("(selected version)");
    expect(rows[0].getAttribute("aria-current")).toBeNull();
    expect(screen.getByText(KEY, { selector: "[data-history='logical-key'] code" })).toBeTruthy();

    const urls = api.calls.map((c) => c.url);
    expect(urls).toContain(`/api/cdr/towers/history?${KEY_QUERY}`);
    expect(urls.some((u) => u.endsWith("/history") && u.includes(V2))).toBe(false);
    const historyCall = api.calls.find((c) => c.url.startsWith("/api/cdr/towers/history?"));
    expect(historyCall?.method).toBe("GET");
    expect(Object.keys(historyCall?.headers ?? {})).toEqual(["accept"]);
  });

  it("shows the verification history of the selected version, and of another version on request", async () => {
    const api = mockApi(routes(byKey(envelope([OLD, CURRENT]))));
    render(<TowersScreen fetchImpl={api.fetchImpl} />);
    await openDetails();
    expect(await screen.findByText("SAMPLE reopened")).toBeTruthy();
    expect(screen.getByText("Verification changes of the selected version.")).toBeTruthy();

    const table = await screen.findByRole("table", { name: "Versions of the logical tower" });
    fireEvent.click(within(within(table).getAllByRole("row")[1]).getByRole("button", { name: "Verifications" }));

    expect(await screen.findByText("SAMPLE site visit")).toBeTruthy();
    expect(screen.queryByText("SAMPLE reopened")).toBeNull();
    expect(screen.getByText("Verification changes of the version valid from 2025-01-01T00:00:00+05:45.")).toBeTruthy();
    expect(api.calls.map((c) => c.url)).toContain(`/api/cdr/towers/${V1}/verifications`);
  });

  it("uses the logical key of the loaded version when the selection carries none", async () => {
    const { logical_key: _omit, ...withoutKey } = CURRENT;
    const api = mockApi(routes(byKey(envelope([OLD, CURRENT])), withoutKey));
    render(<TowersScreen fetchImpl={api.fetchImpl} />);
    await openDetails();
    await screen.findByRole("table", { name: "Versions of the logical tower" });
    const urls = api.calls.map((c) => c.url);
    expect(urls).toContain(`/api/cdr/towers/history?${KEY_QUERY}`);
    expect(urls.some((u) => u === `/api/cdr/towers/${V2}/history`)).toBe(false);
  });

  it("shows a loading state while the history loads", async () => {
    const api = mockApi(routes({ match: /^\/api\/cdr\/towers\/history\?/, method: "GET", pending: true }));
    render(<TowersScreen fetchImpl={api.fetchImpl} />);
    await openDetails();
    expect(await screen.findByText("Loading history…")).toBeTruthy();
  });

  it("shows the empty state when no versions are returned", async () => {
    const api = mockApi(routes(byKey(envelope([]))));
    render(<TowersScreen fetchImpl={api.fetchImpl} />);
    await openDetails();
    expect(await screen.findByText("No versions returned.")).toBeTruthy();
    expect(screen.queryByRole("table", { name: "Versions of the logical tower" })).toBeNull();
  });

  it.each([
    [403, "FORBIDDEN", [], "forbidden", "Not permitted."],
    [404, "NOT_FOUND", [{ issue: "tower_not_found" }], "not-found", "Not found, or not accessible."],
    [400, "VALIDATION_ERROR", [{ issue: "invalid_logical_key" }], "invalid", null],
  ])("shows the fixed error for HTTP %i without echoing the key", async (status, code, details, kind, message) => {
    const api = mockApi(routes(byKey(errorBody(code, details), status)));
    const { container } = render(<TowersScreen fetchImpl={api.fetchImpl} />);
    await openDetails();
    await waitFor(() => expect(container.querySelector(`[data-failure='${kind}']`)).not.toBeNull());
    const alert = container.querySelector(`[data-failure='${kind}']`) as HTMLElement;
    if (message) expect(alert.textContent).toContain(message);
    expect(alert.textContent).toContain(`(HTTP ${status})`);
    expect(alert.textContent).not.toContain(KEY);
    expect(alert.textContent).not.toContain("Fixed server message.");
    // The details and verification log still render independently of the history failure.
    expect(await screen.findByText("SAMPLE reopened")).toBeTruthy();
  });
});
