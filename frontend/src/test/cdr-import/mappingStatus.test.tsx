import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

function json(body: unknown, status = 200) {
  return new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } });
}

const OPTIONS = {
  allowed_file_extensions: ["csv"], max_upload_size_mb: 100, max_files_per_upload: 20, operators: [], format_overrides: ["auto", "csv"],
  contract_fields: ["a_party", "b_party", "timestamp", "case_id"], mappable_fields: ["a_party", "b_party", "timestamp", "case_id"],
  required_fields: ["a_party", "timestamp"], msisdn_rule: "in-msisdn.v1", supported_msisdn_rules: ["in-msisdn.v1"],
  default_source_timezone: "Asia/Kolkata",
};
const FILE = {
  source_file_id: "f1", import_id: "imp-1", case_id: "IN-UI-001", original_filename: "sample_cdr.csv", file_format: "csv",
  declared_media_type: null, detected_media_type: null, size_bytes: 100, sha256: "a".repeat(64), status: "failed",
  received_at: "2026-11-17T10:00:00Z", received_by: "alice", total_rows: 0, accepted_rows: 0, rejected_rows: 0, duplicate_rows: 0,
  duplicate_of_file_id: null, error_code: "X", error_message: "x", processing_started_at: null, processing_completed_at: null,
};
const BATCH = { import_id: "imp-1", case_id: "IN-UI-001", status: "failed", file_count: 1, total_rows: 0, accepted_rows: 0, rejected_rows: 0,
                duplicate_rows: 0, created_at: "2026-11-17T10:00:00Z", started_at: null, completed_at: null, files: [FILE] };

const issue = (code: string, field: string, value: string, severity: "error" | "warning", message: string) =>
  ({ code, severity, message, field_name: field, source_column: field, source_value: value });
const row = (n: number, issues: ReturnType<typeof issue>[], rejected: boolean) => ({
  row_number: n, status: rejected ? "rejected" : "accepted", source_values: { a_party: "9000000001", b_party: "9000000002", timestamp: "2026-10-01T09:00:00" },
  normalized: null, issues,
});

// The preview of the screenshot: every row rejected by the case check, plus warnings, and local times without a confirmed zone.
const ALL_REJECTED = {
  file_name: "sample_cdr.csv", file_format: "csv", detected_media_type: "text/csv", size_bytes: 100, sha256: "a".repeat(64),
  columns: ["a_party", "b_party", "timestamp"],
  suggested_mapping: { a_party: "a_party", b_party: "b_party", timestamp: "timestamp" },
  effective_mapping: { a_party: "a_party", b_party: "b_party", timestamp: "timestamp" },
  rows: [2, 3].map((n) => row(n, [
    issue("CASE_ID_MISMATCH", "case_id", "CASE001", "error", "case_id in the file differs from the import's case."),
    issue("IMEI_FORMAT", "imei", "IMEI001", "warning", "Not a 14/15-digit IMEI."),
  ], true)),
  rows_checked: 2, accepted: 0, rejected: 2, warnings: 2, blank_rows_skipped: 0, truncated: false, parse_error: null,
  mapping_checks: [], ambiguous_mappings: {},
  timezone_summary: { source_timezone: null, rows_with_timestamp: 2, from_source_offset: 0, converted_with_timezone: 0, utc_not_derived: 2,
                      ambiguous_local_time: 0, nonexistent_local_time: 0, example: null },
};
const ALL_GOOD = {
  ...ALL_REJECTED, rows: [2, 3].map((n) => row(n, [], false)), accepted: 2, rejected: 0, warnings: 0,
  timezone_summary: { ...ALL_REJECTED.timezone_summary, source_timezone: "Asia/Kolkata", converted_with_timezone: 2, utc_not_derived: 0 },
};

describe("Mapping & validation: one honest status (API mode, retry page)", () => {
  const fetchMock = vi.fn();
  let preview: unknown = ALL_REJECTED;

  beforeEach(() => {
    vi.stubEnv("VITE_DEMO_MODE", "false");
    vi.stubEnv("VITE_API_BASE_URL", "http://api.test");
    vi.stubGlobal("fetch", fetchMock);
    vi.resetModules();
    sessionStorage.clear();
    fetchMock.mockImplementation(async (url: string) => {
      if (url.endsWith("/auth/me")) return json({ subject: "alice", authenticated: true, all_cases: false, case_ids: ["IN-UI-001", "CASE001"], roles: [] });
      if (url.endsWith("/meta/import-options")) return json(OPTIONS);
      if (url.endsWith("/imports/imp-1")) return json(BATCH);
      if (url.includes("/source-files/f1/preview")) return json(preview);
      return json({});
    });
  });
  afterEach(() => { vi.unstubAllEnvs(); vi.unstubAllGlobals(); fetchMock.mockReset(); sessionStorage.clear(); });

  async function renderPage() {
    const { AppStateProvider } = await import("../../state/cdr-import/AppState");
    const { AppRoutes } = await import("../../app/cdr-import/App");
    render(<MemoryRouter initialEntries={["/imports/imp-1/remap"]}><AppStateProvider><AppRoutes /></AppStateProvider></MemoryRouter>);
    return screen.findByRole("status", { name: "Import status" }, { timeout: 10_000 });  // lazy imports are slow on a busy machine
  }

  it("never says ready while every row is rejected: it says why, blocks Start and offers the case switch", async () => {
    preview = ALL_REJECTED;
    const bar = await renderPage();
    expect(bar).toHaveTextContent("Cannot import yet");
    expect(bar).toHaveTextContent("Every checked row was rejected");
    expect(bar).toHaveTextContent("case_id in the file (CASE001)");
    expect(screen.queryByText(/Ready to import/)).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: /Retry with this mapping/ })).toBeDisabled();
    expect(screen.getByText(/Start import is disabled: 0 importable rows \(case mismatch\)\./)).toBeInTheDocument();
    // the user's case list arrives a moment after the first render, so wait for the action itself
    expect(await screen.findByRole("button", { name: "Switch to case CASE001" })).toBeInTheDocument();
    // counts live in the same bar: no separate stat cards, no separate banners
    expect(bar).toHaveTextContent("Rows rejected");
    expect(document.querySelector(".stat-grid")).toBeNull();
  });

  it("the case switch changes the selected case", async () => {
    preview = ALL_REJECTED;
    const user = userEvent.setup();
    await renderPage();
    await user.click(await screen.findByRole("button", { name: "Switch to case CASE001" }));
    await waitFor(() => expect(JSON.parse(sessionStorage.getItem("cdr-d1-import-draft") ?? "{}").selectedCase).toBe("CASE001"));
  });

  it("explains the missing timezone inside the status (no separate amber banner, no 'select it in Settings')", async () => {
    preview = ALL_REJECTED;
    const bar = await renderPage();
    expect(bar).toHaveTextContent("2 local time(s) without an offset and no confirmed source timezone: processing would fail");
    expect(screen.queryByText(/Select and confirm the timezone in Settings/)).not.toBeInTheDocument();
  });

  it("groups the validation results by rule, errors first, with a severity filter and examples", async () => {
    preview = ALL_REJECTED;
    const user = userEvent.setup();
    await renderPage();
    const groups = document.querySelectorAll(".issue-group");
    expect(groups).toHaveLength(2);  // 4 issues over 2 rows become 2 groups
    expect(groups[0]).toHaveTextContent("CASE_ID_MISMATCH");
    expect(groups[0]).toHaveTextContent("2 rows");
    expect(groups[1]).toHaveTextContent("IMEI_FORMAT");
    await user.click(screen.getByRole("button", { name: /^Warnings/ }));
    expect(document.querySelectorAll(".issue-group")).toHaveLength(1);
    expect(screen.getAllByText(/Row 2 · imei/).length).toBeGreaterThan(0);
  });

  it("is green only when the rows pass and nothing is unresolved", async () => {
    preview = ALL_GOOD;
    const bar = await renderPage();
    expect(bar).toHaveTextContent("Ready to import");
    expect(bar).not.toHaveTextContent("Cannot import");
    await waitFor(() => expect(screen.getByRole("button", { name: /Retry with this mapping/ })).toBeEnabled(), { timeout: 5000 });
  });
});
