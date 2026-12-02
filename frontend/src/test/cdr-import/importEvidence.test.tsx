import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { Checklist, EvidencePanel } from "../../components/cdr-import/ui";
import type { SourceFile } from "../../types/cdr-import/api";
import { countCsvRows, isCountable } from "../../lib/cdr-import/rowCount";

const FILE: SourceFile = {
  source_file_id: "f1", import_id: "i1", case_id: "C1", original_filename: "calls.csv", file_format: "csv",
  declared_media_type: null, detected_media_type: null, size_bytes: 2048, sha256: "a".repeat(64), status: "completed",
  received_at: "2026-11-10T10:00:00Z", received_by: "investigator", total_rows: 7, accepted_rows: 5, rejected_rows: 1,
  duplicate_rows: 1, duplicate_of_file_id: null, error_code: null, error_message: null,
  processing_started_at: null, processing_completed_at: null,
};

describe("import evidence and upload helpers", () => {
  it("counts data rows of a CSV file with and without a trailing newline", async () => {
    expect(await countCsvRows(new File(["a,b\n1,2\n3,4\n"], "x.csv"))).toBe(2);
    expect(await countCsvRows(new File(["a,b\n1,2\n3,4"], "x.csv"))).toBe(2);
    expect(await countCsvRows(new File(["a,b\n"], "x.csv"))).toBe(0);
  });
  it("counts only delimited text files", async () => {
    expect(isCountable("a.CSV")).toBe(true);
    expect(isCountable("a.xlsx")).toBe(false);
    expect(await countCsvRows(new File(["x"], "a.xlsx"))).toBeNull();
  });
  it("shows filename, SHA-256, row count, status and custody state of a file", async () => {
    render(<EvidencePanel file={FILE} />);
    expect(screen.getAllByText("calls.csv").length).toBeGreaterThan(0);
    expect(screen.getByText("a".repeat(64))).toBeInTheDocument();
    expect(screen.getByText(/7 \(5 accepted · 1 rejected · 1 duplicates\)/)).toBeInTheDocument();
    expect(screen.getByText("Chain of custody")).toBeInTheDocument();
    expect(await screen.findByText("Not available")).toBeInTheDocument();  // demonstration mode: no custody call
    expect(screen.getByRole("button", { name: "Verify integrity" })).toBeDisabled();  // needs a configured backend
  });
  it("lists readiness checks with an accessible level", () => {
    render(<Checklist items={[{ level: "ok", text: "fine" }, { level: "bad", text: "blocked" }]} />);
    expect(screen.getByLabelText("OK")).toBeInTheDocument();
    expect(screen.getByLabelText("Blocking")).toBeInTheDocument();
  });
});
