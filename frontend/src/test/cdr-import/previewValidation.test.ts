import { explicitMapping, requestFromAttempt } from "../../pages/cdr-import/FieldMappingPage";
import type { ImportBatch, SourceFile } from "../../types/cdr-import/api";
import { attemptMapping, countsOverlap, retryableFiles } from "../../lib/cdr-import/retryRequest";
import {
  applyAutoMatch, blockingChecks, checkDuration, checkTimestamp, duplicateColumns, relevantFileSettings,
  suggestMapping, validatePreview,
} from "../../lib/cdr-import/previewValidation";

describe("preview validation (mirrors backend rules)", () => {
  it.each(["2026-10-01T09:00:00", "2026-10-01 09:00", "2026-10-01T09:00:00.250", "",
           "2026-10-01T09:00:00+05:30", "2026-10-01T09:00:00Z"])(
    "accepts timestamp %j", (value) => expect(checkTimestamp(value)).toBeNull());

  it.each([
    ["01/10/2026 09:00", "INVALID_TIMESTAMP"],
    ["2026-10-01", "INVALID_TIMESTAMP"],
  ])("rejects timestamp %j", (value, code) => expect(checkTimestamp(value)?.code).toBe(code));

  it("validates durations", () => {
    expect(checkDuration("240")).toBeNull();
    expect(checkDuration("-1")?.code).toBe("INVALID_DURATION");
    expect(checkDuration("1.5")?.code).toBe("INVALID_DURATION");
  });

  it("suggests identity mapping case-insensitively and reports file line numbers", () => {
    const columns = ["Duration_Seconds", "Start"];
    const mapping: Record<string, string> = {
      ...suggestMapping(["duration_seconds", "timestamp"], columns), timestamp: "Start",
    };
    expect(mapping.duration_seconds).toBe("Duration_Seconds");
    const issues = validatePreview(columns, [["5", "2026-01-01T00:00:00"], ["x", "bad"]], mapping);
    expect(issues.map((i) => [i.row, i.field])).toEqual([[3, "timestamp"], [3, "duration_seconds"]]);
  });
});

describe("Auto-match (fills only unmapped fields)", () => {
  const targets = ["record_id", "a_party", "b_party", "timestamp"];
  const suggested = { record_id: "record_id", a_party: "Caller_ID", b_party: "Called Number", timestamp: null };

  it("fills unmapped targets from the suggestions", () => {
    const r = applyAutoMatch(targets, {}, suggested);
    expect(r.mapping).toEqual({ record_id: "record_id", a_party: "Caller_ID", b_party: "Called Number", timestamp: null });
    expect(r.filled).toEqual(["record_id", "a_party", "b_party"]);
  });

  it("never overwrites a manual mapping", () => {
    const r = applyAutoMatch(targets, { a_party: "MSISDN" }, suggested);
    expect(r.mapping.a_party).toBe("MSISDN");
    expect(r.filled).not.toContain("a_party");
  });

  it("skips a suggestion whose column is already used by another field", () => {
    const r = applyAutoMatch(targets, { b_party: "Caller_ID" }, suggested);
    expect(r.mapping.a_party).toBeNull();
    expect(r.mapping.b_party).toBe("Caller_ID");
  });

  it("reports nothing filled when there is nothing new (no silent no-op)", () => {
    const first = applyAutoMatch(targets, {}, suggested);
    expect(applyAutoMatch(targets, first.mapping, suggested).filled).toEqual([]);
  });

  it("demo name matching ignores a BOM on the first header", () => {
    expect(suggestMapping(["record_id"], ["﻿record_id"])).toEqual({ record_id: "﻿record_id" });
  });
});

describe("retry request (corrected mapping, original file settings)", () => {
  it("reuses the failed attempt's file settings and sends only the corrected mapping", () => {
    const file = { parse_options: { encoding: "utf-8", csv_delimiter: ";", sheet_name: null, header_row: 3,
      source_timezone: "Asia/Kathmandu", source_timezone_confirmed: true, date_from: "2026-10-01", date_to: null,
      date_range_mode: "exclude", date_order: "DMY",
      field_mapping: { a_party: "a_party" } } } as unknown as SourceFile;
    expect(requestFromAttempt(file, { a_party: "Caller ID" })).toEqual({
      csv_delimiter: ";", encoding: "utf-8", sheet_name: null, asn1_profile: null, header_row: 3,
      source_timezone: "Asia/Kathmandu", source_timezone_confirmed: true, date_from: "2026-10-01", date_to: null,
      date_range_mode: "exclude", date_order: "DMY",
      field_mapping: { a_party: "Caller ID" },  // the stale mapping of the failed attempt is not reused
    });
  });

  it("falls back to defaults when the attempt stored no options", () => {
    expect(requestFromAttempt({ parse_options: null } as unknown as SourceFile)).toEqual({
      csv_delimiter: ",", encoding: null, sheet_name: null, asn1_profile: null, header_row: 1,
      source_timezone: null, source_timezone_confirmed: false, date_from: null, date_to: null, date_order: null });
  });
});

describe("mapping safety checks", () => {
  it("detects a source column assigned to two fields (case/BOM-insensitive)", () => {
    const dup = duplicateColumns({ a_party: "Caller", b_party: "caller", timestamp: "Start", imei: null });
    expect([...dup.values()]).toEqual([["a_party", "b_party"]]);
    expect(duplicateColumns({ a_party: "Caller", b_party: "Callee" }).size).toBe(0);
  });

  it("only value-type errors block the import; warnings do not", () => {
    const checks = [
      { level: "warning", code: "SOME_VALUES_INVALID" },
      { level: "error", code: "MAPPING_TYPE_MISMATCH" },
      { level: "warning", code: "AMBIGUOUS_MAPPING" },
    ];
    expect(blockingChecks(checks).map((c) => c.code)).toEqual(["MAPPING_TYPE_MISMATCH"]);
    expect(blockingChecks(undefined)).toEqual([]);
  });

  it("sends every target explicitly, unmapped ones as null (auto-mapping can't override them)", () => {
    const targets = ["record_id", "case_id", "a_party", "call_direction", "service_type"];
    expect(explicitMapping(targets, { a_party: "Caller", call_direction: "" })).toEqual({
      record_id: null, a_party: "Caller", call_direction: null, service_type: null });
  });
});

describe("format-specific file settings", () => {
  it.each([
    ["auto", ["csv"], { encoding: true, delimiter: true, sheet: false, headerRow: true }],
    ["auto", ["xlsx"], { encoding: false, delimiter: false, sheet: true, headerRow: true }],
    ["auto", ["xml"], { encoding: true, delimiter: false, sheet: false, headerRow: false }],
    ["auto", ["csv", "xls"], { encoding: true, delimiter: true, sheet: true, headerRow: true }],
    ["xml", ["txt"], { encoding: true, delimiter: false, sheet: false, headerRow: false }],
    ["auto", [], { encoding: true, delimiter: true, sheet: true, headerRow: true }],
    ["auto", ["ipdr"], { encoding: true, delimiter: false, sheet: false, headerRow: false }],
    ["asn1", ["ber"], { encoding: false, delimiter: false, sheet: false, headerRow: false }],
  ])("format %s with %j files", (format, exts, expected) => {
    expect(relevantFileSettings(format, exts as string[])).toEqual(expected);
  });
});

describe("Progress retry and legacy counts", () => {
  const failed = { source_file_id: "f1", status: "failed", original_filename: "a.csv",
    parse_options: { encoding: "utf-8", csv_delimiter: ";", header_row: 2, source_timezone: "Asia/Kathmandu",
      date_order: "DMY", format_provenance: { asn1_profile: "3gpp-ts32298-ha0-cs" },
      field_mapping: { a_party: "Caller", imei: null } } } as unknown as SourceFile;

  it("retries a failed file with its own recorded settings and mapping, not defaults", () => {
    expect(requestFromAttempt(failed, attemptMapping(failed))).toMatchObject({
      csv_delimiter: ";", encoding: "utf-8", header_row: 2, source_timezone: "Asia/Kathmandu", date_order: "DMY",
      asn1_profile: "3gpp-ts32298-ha0-cs", field_mapping: { a_party: "Caller", imei: null } });
  });

  it("only failed or received files are retryable", () => {
    const batch = { files: [failed, { ...failed, source_file_id: "f2", status: "completed" },
                            { ...failed, source_file_id: "f3", status: "received" }] } as unknown as ImportBatch;
    expect(retryableFiles(batch).map((f) => f.source_file_id)).toEqual(["f1", "f3"]);
  });

  it("flags imports whose stored counts overlap (earlier rule) without changing them", () => {
    expect(countsOverlap({ total_rows: 10, accepted_rows: 10, rejected_rows: 0, duplicate_rows: 10 })).toBe(true);
    expect(countsOverlap({ total_rows: 12, accepted_rows: 10, rejected_rows: 1, duplicate_rows: 1 })).toBe(false);
  });
});
