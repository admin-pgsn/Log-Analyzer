import { render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

function json(body: unknown, status = 200) {
  return new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } });
}

const OPTIONS = {
  allowed_file_extensions: ["csv"], max_upload_size_mb: 100, max_files_per_upload: 20, operators: [], format_overrides: ["auto", "csv"],
  contract_fields: ["a_party", "timestamp"], msisdn_rule: "in-msisdn.v1", supported_msisdn_rules: ["in-msisdn.v1"],
};
const file = (over: Record<string, unknown> = {}) => ({
  source_file_id: "f1", import_id: "imp-1", case_id: "IN-UI-001", original_filename: "calls.csv", file_format: "csv",
  declared_media_type: null, detected_media_type: null, size_bytes: 100, sha256: "a".repeat(64), status: "completed",
  received_at: "2026-11-17T10:00:00Z", received_by: "alice", total_rows: 10, accepted_rows: 10, rejected_rows: 0, duplicate_rows: 0,
  duplicate_of_file_id: null, error_code: null, error_message: null, processing_started_at: null, processing_completed_at: null, ...over,
});
const batch = (over: Record<string, unknown> = {}, files = [file()]) => ({
  import_id: "imp-1", case_id: "IN-UI-001", status: "completed", file_count: files.length, total_rows: 10, accepted_rows: 10,
  rejected_rows: 0, duplicate_rows: 0, created_at: "2026-11-17T10:00:00Z", started_at: "2026-11-17T10:00:01Z",
  completed_at: "2026-11-17T10:00:05Z", files, ...over,
});

describe("Progress & results page (API mode)", () => {
  const fetchMock = vi.fn();
  let current: unknown = batch();

  beforeEach(() => {
    vi.stubEnv("VITE_DEMO_MODE", "false");
    vi.stubEnv("VITE_API_BASE_URL", "http://api.test");
    vi.stubGlobal("fetch", fetchMock);
    vi.resetModules();
    sessionStorage.clear();
    fetchMock.mockImplementation(async (url: string) => {
      if (url.endsWith("/auth/me")) return json({ subject: "alice", authenticated: true, all_cases: false, case_ids: ["IN-UI-001"], roles: [] });
      if (url.endsWith("/meta/import-options")) return json(OPTIONS);
      if (url.endsWith("/imports/imp-1")) return json(current);
      return json({});
    });
  });
  afterEach(() => { vi.unstubAllEnvs(); vi.unstubAllGlobals(); fetchMock.mockReset(); sessionStorage.clear(); });

  async function renderPage(state?: unknown) {
    const { AppStateProvider } = await import("../../state/cdr-import/AppState");
    const { AppRoutes } = await import("../../app/cdr-import/App");
    render(
      <MemoryRouter initialEntries={[{ pathname: "/imports/imp-1/progress", state }]}>
        <AppStateProvider><AppRoutes /></AppStateProvider>
      </MemoryRouter>,
    );
    return screen.findByRole("heading", { level: 1, name: "Import Progress & Results" });
  }

  it("a clean finished import: one result line, no 100% bar, no duplicate stat cards, no retry, no step strip", async () => {
    current = batch();
    await renderPage();
    const result = await screen.findByRole("status", { name: "Import result" });
    expect(result).toHaveTextContent("Import completed: all 10 rows accepted");
    expect(screen.queryByText("Batch progress")).not.toBeInTheDocument();
    expect(document.querySelector(".stat-grid")).toBeNull();
    expect(screen.queryByRole("button", { name: /Retry failed files|Start processing/ })).not.toBeInTheDocument();
    expect(screen.queryByLabelText("Import steps")).not.toBeInTheDocument();  // opened without the wizard's state
    expect(screen.getByRole("button", { name: /Validation errors \(0\)/ })).toBeDisabled();
  });

  it("offers the next steps after a successful import", async () => {
    current = batch();
    await renderPage();
    expect(await screen.findByRole("link", { name: "Verify the evidence files" })).toHaveAttribute("href", "/cases/IN-UI-001/evidence");
    expect(await screen.findByRole("link", { name: /Search this case/ })).toHaveAttribute("href", "/search");
  });

  it("shows the step strip right after the wizard", async () => {
    current = batch();
    await renderPage({ processError: null, pendingRequest: null });
    expect(await screen.findByLabelText("Import steps")).toBeInTheDocument();
  });

  it("rejected rows give a warning and a validation-errors link with the count", async () => {
    current = batch({ status: "completed_with_errors", accepted_rows: 7, rejected_rows: 3 }, [file({ status: "completed_with_errors", accepted_rows: 7, rejected_rows: 3 })]);
    await renderPage();
    const result = await screen.findByRole("status", { name: "Import result" });
    expect(result).toHaveTextContent("Completed: 7 of 10 rows imported");
    expect(result).toHaveTextContent("3 row(s) were rejected");
    expect(await screen.findByRole("link", { name: /Validation errors \(3\)/ })).toHaveAttribute("href", "/imports/imp-1/errors");
  });

  it("a failed file is reported as a failure and offers retry and correct-mapping", async () => {
    current = batch({ status: "failed", total_rows: 0, accepted_rows: 0 }, [file({ status: "failed", total_rows: 0, accepted_rows: 0, error_code: "X", error_message: "boom" })]);
    await renderPage();
    expect(await screen.findByRole("status", { name: "Import result" })).toHaveTextContent("Import failed");
    expect(screen.getByRole("button", { name: /Retry failed files/ })).toBeInTheDocument();
    expect(screen.getByRole("link", { name: /Correct mapping/ })).toBeInTheDocument();
    expect(screen.queryByRole("link", { name: "Verify the evidence files" })).not.toBeInTheDocument();  // nothing was imported
  });

  it("while processing it shows the progress bar, not a result", async () => {
    current = batch({ status: "processing", completed_at: null }, [file({ status: "processing" })]);
    await renderPage();
    expect(await screen.findByText("Batch progress")).toBeInTheDocument();
    expect(screen.queryByRole("status", { name: "Import result" })).not.toBeInTheDocument();
  });

  it("several files keep the totals in the result bar", async () => {
    const two = [file(), file({ source_file_id: "f2", original_filename: "b.csv" })];
    current = batch({ file_count: 2, total_rows: 20, accepted_rows: 20 }, two);
    await renderPage();
    const result = await screen.findByRole("status", { name: "Import result" });
    expect(result).toHaveTextContent("Rows processed");
    expect(result).toHaveTextContent("Files");
  });
});
