import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";

import { envelope, errorBody, mockApi, type MockRoute } from "../../test/cdr-location/mockApi";
import {
  COLUMN_MAP_TEXT,
  columnMapParam,
  columnMapProblem,
  columnMapText,
  STANDARD_COLUMNS,
  TowersScreen,
} from "./TowersScreen";

// D3-01 Step D: per-upload column mapping (SYNTHETIC values only).
const BATCH = {
  batch_id: "11111111-2222-4333-8444-555555555555",
  file_id: "f0000000-0000-4000-8000-000000000001",
  status: "rejected_content",
  validate_only: false,
  source_type: "operator_list",
  operator_code: null,
  effective_from: "2026-01-01T00:00:00+05:45",
  requested_by: "uploader-1",
  created_at: "2026-11-01T10:00:00+00:00",
  completed_at: null,
  failure_reason: "missing_required_column",
  duplicate_of_batch_id: null,
  counts: { total: 0, accepted: 0, rejected: 0, warnings: 0, new_versions: 0, closed_versions: 0, unchanged: 0 },
};

function routes(upload?: MockRoute): MockRoute[] {
  return [
    ...(upload ? [upload] : []),
    { match: /^\/api\/cdr\/towers\/imports\?/, method: "GET", body: envelope([BATCH], {}, { limit: 20, next_cursor: null }) },
    { match: /^\/api\/cdr\/towers\/imports\/[^/]+\/errors$/, method: "GET", body: envelope([]) },
    { match: /^\/api\/cdr\/towers\/imports\/[^/]+\/source-verifications$/, method: "GET", body: envelope([]) },
    { match: /^\/api\/cdr\/towers\/imports\/[^/?]+$/, method: "GET", body: envelope(BATCH) },
    { match: /^\/api\/cdr\/towers\?/, method: "GET", body: envelope([], {}, { limit: 50, next_cursor: null }) },
  ];
}

const ACCEPTED: MockRoute = { match: /^\/api\/cdr\/towers\/import\?/, method: "POST", status: 202, body: envelope({ ...BATCH, status: "awaiting_release", failure_reason: null }) };

function fillUpload() {
  const file = new File(["CELL ID\n1\n"], "towers.csv", { type: "text/csv" });
  fireEvent.change(screen.getByLabelText("Tower list file (.csv or .xlsx)"), { target: { files: [file] } });
  fireEvent.change(screen.getByLabelText("Effective from"), { target: { value: "2026-01-01T00:00" } });
}

function uploadUrl(api: ReturnType<typeof mockApi>): URL {
  const post = api.calls.find((c) => c.method === "POST");
  return new URL(post?.url ?? "", "http://x");
}

afterEach(cleanup);

describe("Column mapping helpers", () => {
  it("lists exactly the standard C-02 columns (same order as the server)", () => {
    expect([...STANDARD_COLUMNS]).toEqual([
      "generation",
      "mcc",
      "mnc",
      "area_code",
      "cell_identity",
      "cell_id_kind",
      "latitude",
      "longitude",
      "azimuth_deg",
      "site_name",
      "address",
      "district",
      "province",
    ]);
  });

  it("sends nothing when every field is empty or blank", () => {
    expect(columnMapParam({})).toBeNull();
    expect(columnMapParam({ mcc: "", cell_identity: "   " })).toBeNull();
  });

  it("serialises trimmed, non-empty entries as one JSON object", () => {
    const param = columnMapParam({ cell_identity: "  CELL ID ", latitude: "Lat", mnc: "" });
    expect(param).toBe('{"cell_identity":"CELL ID","latitude":"Lat"}');
    expect(JSON.parse(param ?? "{}")).toEqual({ cell_identity: "CELL ID", latitude: "Lat" });
  });

  it.each([
    [{ cell_identity: "x".repeat(65) }, /longer than 64 characters/],
    [{ cell_identity: "CELL\tID" }, /control characters/],
    [{ cell_identity: "ID", site_name: " id " }, /same file header/],
  ])("rejects %o", (map, message) => {
    expect(columnMapProblem(map)).toMatch(message);
  });

  it.each([[{}], [{ cell_identity: "x".repeat(64) }], [{ latitude: "longitude", longitude: "latitude" }]])("accepts %o", (map) => {
    expect(columnMapProblem(map)).toBeNull();
  });

  it("explains only the fixed mapping codes", () => {
    expect(columnMapText("invalid_column_map")).toBe(COLUMN_MAP_TEXT.invalid_column_map);
    expect(columnMapText("column_map_conflict")).toMatch(/ambiguous/);
    expect(columnMapText("missing_required_column")).toMatch(/missing from the file/);
    expect(columnMapText("constructor")).toBeNull();
    expect(columnMapText("file_too_large")).toBeNull();
    expect(columnMapText(null)).toBeNull();
  });
});

describe("TowersScreen upload with a column mapping", () => {
  it("the mapping section is collapsed and an upload without mapping sends no column_map", async () => {
    const api = mockApi(routes(ACCEPTED));
    const { container } = render(<TowersScreen fetchImpl={api.fetchImpl} />);
    const details = container.querySelector("details[data-section='column-mapping']") as HTMLDetailsElement;
    expect(details.open).toBe(false);
    expect(within(details).getAllByRole("textbox")).toHaveLength(STANDARD_COLUMNS.length);
    fillUpload();
    fireEvent.click(screen.getByRole("button", { name: "Upload file" }));
    expect(await screen.findByText(/Upload accepted \(HTTP 202\)/)).toBeTruthy();
    expect(uploadUrl(api).searchParams.has("column_map")).toBe(false);
  });

  it("sends one trimmed JSON column_map parameter", async () => {
    const api = mockApi(routes(ACCEPTED));
    render(<TowersScreen fetchImpl={api.fetchImpl} />);
    fillUpload();
    fireEvent.change(screen.getByLabelText("File header for cell_identity"), { target: { value: " CELL ID " } });
    fireEvent.change(screen.getByLabelText("File header for generation"), { target: { value: "Network Gen" } });
    fireEvent.click(screen.getByRole("button", { name: "Upload file" }));
    expect(await screen.findByText(/Upload accepted \(HTTP 202\)/)).toBeTruthy();
    const url = uploadUrl(api);
    expect(url.searchParams.getAll("column_map")).toHaveLength(1);
    expect(JSON.parse(url.searchParams.get("column_map") ?? "{}")).toEqual({ generation: "Network Gen", cell_identity: "CELL ID" });
    expect(url.searchParams.get("source_type")).toBe("operator_list");
  });

  it("does not upload with an invalid mapping", async () => {
    const api = mockApi(routes(ACCEPTED));
    render(<TowersScreen fetchImpl={api.fetchImpl} />);
    await waitFor(() => expect(api.calls.length).toBeGreaterThan(0));
    fillUpload();
    fireEvent.change(screen.getByLabelText("File header for cell_identity"), { target: { value: "ID" } });
    fireEvent.change(screen.getByLabelText("File header for site_name"), { target: { value: "id" } });
    fireEvent.click(screen.getByRole("button", { name: "Upload file" }));
    expect(screen.getByText("Two columns are mapped to the same file header.")).toBeTruthy();
    expect(api.calls.some((c) => c.method === "POST")).toBe(false);
  });

  it("explains a server mapping refusal with a fixed message", async () => {
    const refused: MockRoute = {
      match: /^\/api\/cdr\/towers\/import\?/,
      method: "POST",
      status: 400,
      body: errorBody("VALIDATION_ERROR", [{ field: null, issue: "column_map_conflict" }]),
    };
    const api = mockApi(routes(refused));
    render(<TowersScreen fetchImpl={api.fetchImpl} />);
    fillUpload();
    fireEvent.change(screen.getByLabelText("File header for cell_identity"), { target: { value: "CELL ID" } });
    fireEvent.click(screen.getByRole("button", { name: "Upload file" }));
    expect(await screen.findByText(COLUMN_MAP_TEXT.column_map_conflict)).toBeTruthy();
  });

  it("explains a batch that failed on a mapped header", async () => {
    const api = mockApi(routes());
    render(<TowersScreen fetchImpl={api.fetchImpl} />);
    fireEvent.click(await screen.findByRole("button", { name: "Open batch" }));
    expect(await screen.findByText(/missing_required_column – A required column, or a file header named/)).toBeTruthy();
  });
});
