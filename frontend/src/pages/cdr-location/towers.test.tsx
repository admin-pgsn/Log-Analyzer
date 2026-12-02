import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import type { FetchLike } from "../../api/cdr-location/client";

import { envelope, errorBody, mockApi, type MockRoute } from "../../test/cdr-location/mockApi";
import { filterProblem, MAX_CSV_BYTES, NO_FILTERS, towerFileProblem, TowersScreen, uploadMediaType, XLSX_MEDIA_TYPE } from "./TowersScreen";

const BATCH_ID = "11111111-2222-4333-8444-555555555555";
const TOWER_ID = "aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee";

const BATCH = {
  batch_id: BATCH_ID,
  file_id: "f0000000-0000-4000-8000-000000000001",
  status: "awaiting_release",
  validate_only: false,
  source_type: "operator_list",
  operator_code: "NTC",
  effective_from: "2026-01-01T00:00:00+05:45",
  requested_by: "uploader-1",
  created_at: "2026-11-01T10:00:00+00:00",
  completed_at: null,
  failure_reason: null,
  duplicate_of_batch_id: null,
  counts: { total: 10, accepted: 8, rejected: 2, warnings: 0, new_versions: 0, closed_versions: 0, unchanged: 0 },
};

const TOWER = {
  tower_version_id: TOWER_ID,
  logical_key: "4G|429|01|1001|20001",
  network_generation: "4G",
  mcc: "429",
  mnc: "01",
  site_name: "SAMPLE Site Alpha",
  district: "Kathmandu",
  latitude: 27.7172,
  longitude: 85.324,
  coordinates_status: "verified",
  verification_status: "unverified",
  valid_from: "2026-01-01T00:00:00+05:45",
  valid_to: null,
  change_type: "new",
};

const ROW_ERRORS = [
  { row_number: 4, field: "latitude", code: "out_of_range", severity: "error", message: "Latitude is outside the allowed range." },
];

function routes(overrides: MockRoute[] = []): MockRoute[] {
  return [
    ...overrides,
    { match: /^\/api\/cdr\/towers\/imports\?/, method: "GET", body: envelope([BATCH], {}, { limit: 20, next_cursor: null }) },
    { match: /^\/api\/cdr\/towers\/imports\/[^/]+\/errors$/, method: "GET", body: envelope(ROW_ERRORS) },
    { match: /^\/api\/cdr\/towers\/imports\/[^/?]+$/, method: "GET", body: envelope(BATCH) },
    { match: /^\/api\/cdr\/towers\?/, method: "GET", body: envelope([TOWER], { location_precision: "approximate_tower_based" }, { limit: 50, next_cursor: "TCUR" }) },
    { match: /^\/api\/cdr\/towers\/history\?logical_key=/, method: "GET", body: envelope([TOWER]) },
    { match: /^\/api\/cdr\/towers\/[^/]+\/history$/, method: "GET", body: envelope([TOWER]) },
    { match: /^\/api\/cdr\/towers\/[^/]+\/verifications$/, method: "GET", body: envelope([{ log_id: 1, old_status: "unverified", new_status: "verified", note: "checked", actor: "rev-1", recorded_at: "2026-11-02T00:00:00+00:00" }]) },
    { match: /^\/api\/cdr\/towers\/[^/?]+$/, method: "GET", body: envelope(TOWER) },
  ];
}

afterEach(cleanup);

describe("TowersScreen", () => {
  it("shows loading states while the register and batch list load", async () => {
    const api = mockApi([{ match: /./, pending: true }]);
    render(<TowersScreen fetchImpl={api.fetchImpl} />);
    expect((await screen.findAllByText("Loading…")).length).toBe(2);
    expect(api.calls.map((c) => c.url).sort()).toEqual(["/api/cdr/towers/imports?limit=20", "/api/cdr/towers?limit=50"]);
    for (const call of api.calls) expect(Object.keys(call.headers)).toEqual(["accept"]);
  });

  it("renders batches (pending review) and the tower register", async () => {
    const api = mockApi(routes());
    const { container } = render(<TowersScreen fetchImpl={api.fetchImpl} />);
    expect(await screen.findByText("PENDING REVIEW (awaiting_release)")).toBeTruthy();
    expect(await screen.findByText("SAMPLE Site Alpha")).toBeTruthy();
    expect(container.querySelector("[data-notice='serving-tower']")).not.toBeNull();
    expect(container.textContent).toContain("CSV or XLSX, up to 20 MB");
  });

  it("401 and 403 use fixed messages", async () => {
    const api = mockApi([
      { match: /imports/, status: 401, body: errorBody("UNAUTHENTICATED") },
      { match: /./, status: 403, body: errorBody("FORBIDDEN") },
    ]);
    render(<TowersScreen fetchImpl={api.fetchImpl} />);
    expect(await screen.findByText(/Session unavailable – platform session contract pending/)).toBeTruthy();
    expect(await screen.findByText("Not permitted.")).toBeTruthy();
  });

  it("shows empty states", async () => {
    const api = mockApi([
      { match: /imports/, body: envelope([], {}, { limit: 20, next_cursor: null }) },
      { match: /./, body: envelope([], {}, { limit: 50, next_cursor: null }) },
    ]);
    render(<TowersScreen fetchImpl={api.fetchImpl} />);
    expect(await screen.findByText("No import batches.")).toBeTruthy();
    expect(await screen.findByText("No tower versions match these filters.")).toBeTruthy();
  });

  it("opens a batch: status, row errors (row/field/code/message only), review requires a note", async () => {
    const api = mockApi(
      routes([
        { match: /\/release$/, method: "POST", status: 409, body: errorBody("CONFLICT", [{ issue: "validate_only_batch" }]) },
      ]),
    );
    const { container } = render(<TowersScreen fetchImpl={api.fetchImpl} />);
    fireEvent.click(await screen.findByRole("button", { name: "Open batch" }));
    expect(await screen.findByText("Latitude is outside the allowed range.")).toBeTruthy();
    expect(screen.getByText("out_of_range")).toBeTruthy();
    expect(container.querySelector("[data-batch-status='awaiting_release']")?.textContent).toContain("PENDING REVIEW");
    // Severity is not displayed (row, field, code, message only).
    expect(container.textContent).not.toMatch(/\berror\b · /);
    fireEvent.click(screen.getByRole("button", { name: "Release" }));
    expect(screen.getByText(/A review note \(at least 3 characters\) is required/)).toBeTruthy();
    fireEvent.change(screen.getByLabelText("Review note (required)"), { target: { value: "Checked against source" } });
    fireEvent.click(screen.getByRole("button", { name: "Release" }));
    expect(await screen.findByText("The request conflicts with the current state.")).toBeTruthy();
    expect(screen.getByText("validate_only_batch")).toBeTruthy();
    const post = api.calls.find((c) => c.method === "POST");
    expect(post?.url).toBe(`/api/cdr/towers/imports/${BATCH_ID}/release`);
    expect(JSON.parse(post?.body ?? "{}")).toEqual({ note: "Checked against source" });
  });

  it("uploads a CSV as a raw text/csv body with the documented query parameters", async () => {
    const api = mockApi(
      routes([{ match: /^\/api\/cdr\/towers\/import\?/, method: "POST", status: 202, body: envelope({ ...BATCH, status: "validated_only" }) }]),
    );
    render(<TowersScreen fetchImpl={api.fetchImpl} />);
    const file = new File(["mcc,mnc\n429,01\n"], "towers_2026.csv", { type: "text/csv" });
    fireEvent.change(screen.getByLabelText("Tower list file (.csv or .xlsx)"), { target: { files: [file] } });
    fireEvent.change(screen.getByLabelText("Effective from"), { target: { value: "2026-01-01T00:00" } });
    fireEvent.click(screen.getByLabelText(/Validate\s+only/));
    fireEvent.click(screen.getByRole("button", { name: "Upload file" }));
    expect(await screen.findByText(/Upload accepted \(HTTP 202\)/)).toBeTruthy();
    const post = api.calls.find((c) => c.method === "POST");
    expect(post?.headers["content-type"]).toBe("text/csv");
    expect(post?.body).toBe("[binary]");
    const url = new URL(post?.url ?? "", "http://x");
    expect(url.pathname).toBe("/api/cdr/towers/import");
    expect(url.searchParams.get("source_type")).toBe("operator_list");
    expect(url.searchParams.get("filename")).toBe("towers_2026.csv");
    expect(url.searchParams.get("validate_only")).toBe("true");
    expect(url.searchParams.get("effective_from")).toMatch(/^2026-01-01T00:00:00[+-]\d{2}:\d{2}$/);
  });

  it("413 on upload shows the fixed too-large message", async () => {
    const api = mockApi(routes([{ match: /^\/api\/cdr\/towers\/import\?/, method: "POST", status: 413, body: errorBody("PAYLOAD_TOO_LARGE") }]));
    render(<TowersScreen fetchImpl={api.fetchImpl} />);
    fireEvent.change(screen.getByLabelText("Tower list file (.csv or .xlsx)"), { target: { files: [new File(["a"], "t.csv")] } });
    fireEvent.change(screen.getByLabelText("Effective from"), { target: { value: "2026-01-01T00:00" } });
    fireEvent.click(screen.getByRole("button", { name: "Upload file" }));
    expect(await screen.findByText("The file is too large.")).toBeTruthy();
  });

  it("refuses other types, unsafe names and names with long digit runs before any request", () => {
    expect(towerFileProblem(new File(["a"], "towers.xls"))).toMatch(/Only \.csv or \.xlsx/);
    expect(towerFileProblem(new File(["a"], "towers.txt"))).toMatch(/Only \.csv or \.xlsx/);
    expect(towerFileProblem(new File(["a"], "../x.csv"))).not.toBeNull();
    expect(towerFileProblem(new File(["a"], "list_9841000001.csv"))).toMatch(/long digit runs/);
    expect(towerFileProblem(new File([""], "empty.csv"))).toMatch(/empty/);
    const big = new File(["a"], "big.xlsx");
    Object.defineProperty(big, "size", { value: MAX_CSV_BYTES + 1 });
    expect(towerFileProblem(big)).toMatch(/20 MB/);
    expect(towerFileProblem(new File(["a"], "ok.csv"))).toBeNull();
    expect(towerFileProblem(new File(["a"], "ok.xlsx"))).toBeNull();
    expect(uploadMediaType("Towers.XLSX")).toBe(XLSX_MEDIA_TYPE);
    expect(uploadMediaType("towers.csv")).toBe("text/csv");
  });

  it("filters the register, pages with the keyset cursor and shows details, history and verification", async () => {
    const api = mockApi(
      routes([{ match: /^\/api\/cdr\/towers\/[^/]+\/verifications$/, method: "POST", body: envelope({ ...TOWER, verification_status: "verified" }) }]),
    );
    render(<TowersScreen fetchImpl={api.fetchImpl} />);
    await screen.findByText("SAMPLE Site Alpha");
    fireEvent.change(screen.getByLabelText("Generation"), { target: { value: "4G" } });
    fireEvent.change(screen.getByLabelText("MCC"), { target: { value: "429" } });
    fireEvent.change(screen.getByLabelText("MNC"), { target: { value: "01" } });
    fireEvent.change(screen.getByLabelText("District"), { target: { value: "Kathmandu" } });
    fireEvent.change(screen.getByLabelText("Verification status"), { target: { value: "verified" } });
    fireEvent.change(screen.getByLabelText(/As of/), { target: { value: "2026-06-01T00:00" } });
    fireEvent.click(screen.getByRole("button", { name: "Search towers" }));
    await waitFor(() => expect(api.calls.filter((c) => c.url.startsWith("/api/cdr/towers?")).length).toBe(2));
    const search = new URL(api.calls.filter((c) => c.url.startsWith("/api/cdr/towers?"))[1].url, "http://x").searchParams;
    expect(search.get("generation")).toBe("4G");
    expect(search.get("mcc")).toBe("429");
    expect(search.get("mnc")).toBe("01");
    expect(search.get("district")).toBe("Kathmandu");
    expect(search.get("verification_status")).toBe("verified");
    expect(search.get("as_of")).toMatch(/^2026-06-01T00:00:00[+-]\d{2}:\d{2}$/);

    fireEvent.click(await screen.findByRole("button", { name: "Next towers" }));
    await waitFor(() => expect(api.calls.some((c) => c.url.includes("cursor=TCUR"))).toBe(true));
    expect(api.calls.find((c) => c.url.includes("cursor=TCUR"))?.url).toContain("district=Kathmandu");

    fireEvent.click(await screen.findByRole("button", { name: "Tower details" }));
    expect(await screen.findByText("Version history (oldest first)")).toBeTruthy();
    expect(await screen.findByText("checked")).toBeTruthy();
    fireEvent.change(screen.getByLabelText("New status"), { target: { value: "disputed" } });
    fireEvent.change(screen.getByLabelText("Verification note (required)"), { target: { value: "Site moved" } });
    fireEvent.change(screen.getByLabelText("Evidence reference (optional)"), { target: { value: "EV-77" } });
    fireEvent.click(screen.getByRole("button", { name: "Record verification" }));
    expect(await screen.findByText("Verification recorded.")).toBeTruthy();
    const post = api.calls.find((c) => c.method === "POST");
    expect(post?.url).toBe(`/api/cdr/towers/${TOWER_ID}/verifications`);
    expect(JSON.parse(post?.body ?? "{}")).toEqual({ status: "disputed", note: "Site moved", evidence_reference: "EV-77" });
  });

  it("rejects invalid filters without calling the API", async () => {
    const api = mockApi(routes());
    render(<TowersScreen fetchImpl={api.fetchImpl} />);
    await screen.findByText("SAMPLE Site Alpha");
    const before = api.calls.length;
    fireEvent.change(screen.getByLabelText("MCC"), { target: { value: "42" } });
    fireEvent.click(screen.getByRole("button", { name: "Search towers" }));
    expect(screen.getByText("MCC must be 3 digits.")).toBeTruthy();
    expect(api.calls.length).toBe(before);
  });
});

describe("TowersScreen N3: resume and additional register filters", () => {
  it("offers resume for a pending (non validate-only) batch and shows the server conflict", async () => {
    const api = mockApi(
      routes([{ match: /\/resume$/, method: "POST", status: 409, body: errorBody("CONFLICT", [{ issue: "file_not_released" }]) }]),
    );
    render(<TowersScreen fetchImpl={api.fetchImpl} />);
    fireEvent.click(await screen.findByRole("button", { name: "Open batch" }));
    fireEvent.click(await screen.findByRole("button", { name: "Resume import" }));
    expect(await screen.findByText("file_not_released")).toBeTruthy();
    const post = api.calls.find((c) => c.method === "POST");
    expect(post?.url).toBe(`/api/cdr/towers/imports/${BATCH_ID}/resume`);
  });

  it("resume success reloads the batch and shows the new status", async () => {
    const api = mockApi(
      routes([{ match: /\/resume$/, method: "POST", body: envelope({ ...BATCH, status: "completed" }) }]),
    );
    render(<TowersScreen fetchImpl={api.fetchImpl} />);
    fireEvent.click(await screen.findByRole("button", { name: "Open batch" }));
    fireEvent.click(await screen.findByRole("button", { name: "Resume import" }));
    expect(await screen.findByText("Import resumed: batch status completed.")).toBeTruthy();
    await waitFor(() =>
      expect(api.calls.filter((c) => c.url === `/api/cdr/towers/imports/${BATCH_ID}`).length).toBeGreaterThanOrEqual(2),
    );
  });

  it("does not offer resume for validate-only or completed batches", async () => {
    for (const batch of [{ ...BATCH, validate_only: true }, { ...BATCH, status: "completed" }]) {
      const api = mockApi([
        { match: /^\/api\/cdr\/towers\/imports\/[^/?]+$/, method: "GET", body: envelope(batch) },
        ...routes(),
      ]);
      render(<TowersScreen fetchImpl={api.fetchImpl} />);
      fireEvent.click(await screen.findByRole("button", { name: "Open batch" }));
      await screen.findByText("Latitude is outside the allowed range.");
      expect(screen.queryByRole("button", { name: "Resume import" })).toBeNull();
      cleanup();
    }
  });

  it("sends area code, cell identity, operator code and the near search as query parameters", async () => {
    const api = mockApi(routes());
    render(<TowersScreen fetchImpl={api.fetchImpl} />);
    await screen.findByText("SAMPLE Site Alpha");
    fireEvent.change(screen.getByLabelText("Area code (LAC/TAC, decimal)"), { target: { value: "1001" } });
    fireEvent.change(screen.getByLabelText("Cell identity (decimal)"), { target: { value: "20001" } });
    fireEvent.change(screen.getByLabelText("Operator code"), { target: { value: "NTC" } });
    fireEvent.change(screen.getByLabelText("Near latitude"), { target: { value: "27.7" } });
    fireEvent.change(screen.getByLabelText("Near longitude"), { target: { value: "85.3" } });
    fireEvent.change(screen.getByLabelText("Radius (km, max 100)"), { target: { value: "2.5" } });
    fireEvent.click(screen.getByRole("button", { name: "Search towers" }));
    await waitFor(() => expect(api.calls.filter((c) => c.url.startsWith("/api/cdr/towers?")).length).toBe(2));
    const search = new URL(api.calls.filter((c) => c.url.startsWith("/api/cdr/towers?"))[1].url, "http://x").searchParams;
    expect(search.get("area_code")).toBe("1001");
    expect(search.get("cell_identity")).toBe("20001");
    expect(search.get("operator_code")).toBe("NTC");
    expect(search.get("near_lat")).toBe("27.7");
    expect(search.get("near_lon")).toBe("85.3");
    expect(search.get("radius_m")).toBe("2500");
  });

  it.each([
    [{ area_code: "16777216" }, /Area code must be a whole number/],
    [{ cell_identity: "-1" }, /Cell identity must be a whole number/],
    [{ operator_code: "ntc" }, /Operator code: up to 16/],
    [{ near_lat: "27.7" }, /latitude, longitude and radius together/],
    [{ near_lat: "27.7", near_lon: "85.3", radius_km: "101" }, /at most 100 km/],
    [{ near_lat: "95", near_lon: "85.3", radius_km: "1" }, /valid near latitude/],
  ])("rejects invalid filter %o without calling the API", (patch, message) => {
    expect(filterProblem({ ...NO_FILTERS, ...patch })).toMatch(message);
  });
});

describe("TowersScreen release time limit", () => {
  it("a release that takes longer than the default 5 s limit is not aborted (synchronous import)", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      let finish: (r: Response) => void = () => undefined;
      const base = mockApi(routes());
      const fetchImpl: FetchLike = (url, init) => {
        if (url.endsWith("/release") && init.method === "POST") {
          return new Promise<Response>((resolve, reject) => {
            finish = resolve;
            init.signal?.addEventListener("abort", () => reject(new DOMException("aborted", "AbortError")));
          });
        }
        return base.fetchImpl(url, init);
      };
      render(<TowersScreen fetchImpl={fetchImpl} />);
      fireEvent.click(await screen.findByRole("button", { name: "Open batch" }));
      await screen.findByText("Latitude is outside the allowed range.");
      fireEvent.change(screen.getByLabelText("Review note (required)"), { target: { value: "SYNTHETIC review" } });
      fireEvent.click(screen.getByRole("button", { name: "Release" }));
      await vi.advanceTimersByTimeAsync(30_000);
      expect(screen.queryByText("The request timed out.")).toBeNull();
      finish(new Response(JSON.stringify(envelope({ ...BATCH, status: "completed" })), { status: 200, headers: { "Content-Type": "application/json" } }));
      await waitFor(() => expect(screen.queryByText("Submitting decision…")).toBeNull());
      expect(screen.queryByText("The request timed out.")).toBeNull();
    } finally {
      vi.useRealTimers();
    }
  });
});

describe("TowersScreen D3-01 Step C: bounding-box and site filters", () => {
  const registerCalls = (api: ReturnType<typeof mockApi>) => api.calls.filter((c) => c.url.startsWith("/api/cdr/towers?"));
  const paramsOf = (url: string) => new URL(url, "http://x").searchParams;
  const NEW_PARAMS = ["site_id", "site_name", "min_lat", "min_lon", "max_lat", "max_lon"];

  it("the initial register request carries none of the new parameters", async () => {
    const api = mockApi(routes());
    render(<TowersScreen fetchImpl={api.fetchImpl} />);
    await screen.findByText("SAMPLE Site Alpha");
    const first = paramsOf(registerCalls(api)[0].url);
    expect([...first.keys()].sort()).toEqual(["limit"]);
    for (const name of NEW_PARAMS) expect(first.has(name)).toBe(false);
  });

  it("sends site id, site name and the four bounding-box values and keeps them on the next page", async () => {
    const api = mockApi(routes());
    render(<TowersScreen fetchImpl={api.fetchImpl} />);
    await screen.findByText("SAMPLE Site Alpha");
    fireEvent.change(screen.getByLabelText(/Site ID/), { target: { value: " 100100 " } });
    fireEvent.change(screen.getByLabelText(/Site name/), { target: { value: " syn-ktm-001 " } });
    fireEvent.change(screen.getByLabelText("Minimum latitude"), { target: { value: "27.6" } });
    fireEvent.change(screen.getByLabelText("Minimum longitude"), { target: { value: "85.2" } });
    fireEvent.change(screen.getByLabelText("Maximum latitude"), { target: { value: "27.8" } });
    fireEvent.change(screen.getByLabelText("Maximum longitude"), { target: { value: "85.4" } });
    fireEvent.click(screen.getByRole("button", { name: "Search towers" }));
    await waitFor(() => expect(registerCalls(api).length).toBe(2));
    const search = paramsOf(registerCalls(api)[1].url);
    expect(search.get("site_id")).toBe("100100");
    expect(search.get("site_name")).toBe("syn-ktm-001");
    expect([search.get("min_lat"), search.get("min_lon"), search.get("max_lat"), search.get("max_lon")]).toEqual(["27.6", "85.2", "27.8", "85.4"]);
    expect(search.has("near_lat")).toBe(false);

    fireEvent.click(await screen.findByRole("button", { name: "Next towers" }));
    await waitFor(() => expect(registerCalls(api).length).toBe(3));
    const next = paramsOf(registerCalls(api)[2].url);
    expect(next.get("cursor")).toBe("TCUR");
    for (const name of NEW_PARAMS) expect(next.get(name)).toBe(search.get(name));
  });

  it("does not submit an invalid box or a box combined with the near search", async () => {
    const api = mockApi(routes());
    render(<TowersScreen fetchImpl={api.fetchImpl} />);
    await screen.findByText("SAMPLE Site Alpha");
    const before = api.calls.length;
    fireEvent.change(screen.getByLabelText("Minimum latitude"), { target: { value: "27.8" } });
    fireEvent.change(screen.getByLabelText("Minimum longitude"), { target: { value: "85.2" } });
    fireEvent.change(screen.getByLabelText("Maximum latitude"), { target: { value: "27.6" } });
    fireEvent.change(screen.getByLabelText("Maximum longitude"), { target: { value: "85.4" } });
    fireEvent.click(screen.getByRole("button", { name: "Search towers" }));
    expect(screen.getByText("Bounding-box minimums must be below the maximums.")).toBeTruthy();

    fireEvent.change(screen.getByLabelText("Minimum latitude"), { target: { value: "27.6" } });
    fireEvent.change(screen.getByLabelText("Maximum latitude"), { target: { value: "27.8" } });
    fireEvent.change(screen.getByLabelText("Near latitude"), { target: { value: "27.7" } });
    fireEvent.change(screen.getByLabelText("Near longitude"), { target: { value: "85.3" } });
    fireEvent.change(screen.getByLabelText("Radius (km, max 100)"), { target: { value: "1" } });
    fireEvent.click(screen.getByRole("button", { name: "Search towers" }));
    expect(screen.getByText("Use either the bounding box or the near search, not both.")).toBeTruthy();
    expect(api.calls.length).toBe(before);
  });

  const BOX = { min_lat: "27.6", min_lon: "85.2", max_lat: "27.8", max_lon: "85.4" };
  const NEAR = { near_lat: "27.7", near_lon: "85.3", radius_km: "1" };

  it.each([
    [{ min_lat: "27.6" }, /needs minimum and maximum latitude and longitude together/],
    [{ ...BOX, max_lon: " " }, /together/],
    [{ ...BOX, min_lat: "-90.5" }, /latitudes must be decimal degrees from -90 to 90/],
    [{ ...BOX, max_lat: "91" }, /latitudes must be/],
    [{ ...BOX, min_lon: "-181" }, /longitudes must be decimal degrees from -180 to 180/],
    [{ ...BOX, max_lon: "1e2" }, /longitudes must be/],
    [{ ...BOX, max_lon: "Infinity" }, /longitudes must be/],
    [{ ...BOX, min_lat: "0x1" }, /latitudes must be/],
    [{ ...BOX, min_lat: "27.8", max_lat: "27.6" }, /minimums must be below the maximums/],
    [{ ...BOX, min_lon: "85.4", max_lon: "85.4" }, /minimums must be below the maximums/],
    [{ ...BOX, ...NEAR }, /either the bounding box or the near search/],
    [{ ...BOX, near_lat: "27.7" }, /latitude, longitude and radius together/],
    [{ site_id: "-1" }, /Site ID must be a whole number from 0 to 4294967295/],
    [{ site_id: "4294967296" }, /Site ID must be/],
    [{ site_id: "1.5" }, /Site ID must be/],
    [{ site_name: "x".repeat(129) }, /Site name is too long/],
  ])("rejects %o", (patch, message) => {
    expect(filterProblem({ ...NO_FILTERS, ...patch })).toMatch(message);
  });

  it.each([
    [BOX],
    [{ min_lat: "-90", min_lon: "-180", max_lat: "90", max_lon: "180" }],
    [{ site_id: "0" }],
    [{ site_id: "4294967295" }],
    [{ site_name: "x".repeat(128) }],
    [{ ...BOX, site_id: "7", site_name: "SYN-KTM-001" }],
    [NEAR],
    [{}],
  ])("accepts %o", (patch) => {
    expect(filterProblem({ ...NO_FILTERS, ...patch })).toBeNull();
  });
});
