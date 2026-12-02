/**
 * DEMONSTRATION DATA ONLY: synthetic values for building the UI before backend
 * integration. Nothing here is a real import, case or CDR. Every identifier is
 * prefixed DEMO so it cannot be mistaken for real data.
 *
 * Replace by switching `src/services/importsService.ts` to the backend API;
 * no page imports this module directly.
 */
import type { ImportBatch, ImportOptions, ValidationIssue } from "../../types/cdr-import/api";

export const DEMO_CASES = ["DEMO-CASE-01", "DEMO-CASE-02", "DEMO-CASE-03"];

export const DEMO_ANALYST = { name: "Demo Analyst", role: "Analyst (demo session)" };

export const DEMO_OPERATORS = ["Demo Operator A", "Demo Operator B", "Other / unknown"];

/** Mirrors GET /meta/import-options defaults. */
export const DEMO_IMPORT_OPTIONS: ImportOptions = {
  allowed_file_extensions: ["csv", "xls", "xlsx", "xml"],
  max_upload_size_mb: 100,
  max_files_per_upload: 20,
  contract_fields: [
    "record_id", "case_id", "import_id", "a_party", "b_party", "timestamp",
    "duration_seconds", "call_type", "imei", "imsi", "tower_id", "lac",
    "operator", "network_type", "source_file",
  ],
  required_fields: ["a_party", "timestamp"],  // demo only; real list = REQUIRED_CDR_FIELDS
  msisdn_rule: "np-msisdn.v1",  // demo data keeps the legacy Nepal profile
  supported_msisdn_rules: ["in-msisdn.v1", "np-msisdn.v1"],
  default_source_timezone: "Asia/Kathmandu",
};

const sha = (seed: string) => (seed.repeat(64)).slice(0, 64);

export const DEMO_IMPORTS: ImportBatch[] = [
  {
    import_id: "d3m0a001-0000-4000-8000-000000000001",
    case_id: "DEMO-CASE-01",
    status: "processing",
    file_count: 3,
    total_rows: 1840,
    accepted_rows: 1690,
    rejected_rows: 41,
    duplicate_rows: 12,
    created_at: "2026-11-07T09:12:00Z",
    started_at: "2026-11-07T09:12:05Z",
    completed_at: null,
    files: [
      {
        source_file_id: "d3m0f001-0000-4000-8000-000000000001",
        import_id: "d3m0a001-0000-4000-8000-000000000001",
        case_id: "DEMO-CASE-01",
        original_filename: "demo_operator_a_week1.csv",
        file_format: "csv", declared_media_type: "text/csv", detected_media_type: "text/plain",
        size_bytes: 482_113, sha256: sha("a1"), status: "completed_with_errors",
        received_at: "2026-11-07T09:12:00Z", received_by: "demo.analyst",
        total_rows: 1200, accepted_rows: 1147, rejected_rows: 41, duplicate_rows: 12,
        duplicate_of_file_id: null, error_code: null, error_message: null,
        processing_started_at: "2026-11-07T09:12:05Z", processing_completed_at: "2026-11-07T09:12:21Z",
      },
      {
        source_file_id: "d3m0f002-0000-4000-8000-000000000002",
        import_id: "d3m0a001-0000-4000-8000-000000000001",
        case_id: "DEMO-CASE-01",
        original_filename: "demo_operator_a_week2.xlsx",
        file_format: "xlsx", declared_media_type: null,
        detected_media_type: "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        size_bytes: 201_448, sha256: sha("b2"), status: "processing",
        received_at: "2026-11-07T09:12:00Z", received_by: "demo.analyst",
        total_rows: 640, accepted_rows: 543, rejected_rows: 0, duplicate_rows: 0,
        duplicate_of_file_id: null, error_code: null, error_message: null,
        processing_started_at: "2026-11-07T09:12:22Z", processing_completed_at: null,
      },
      {
        source_file_id: "d3m0f003-0000-4000-8000-000000000003",
        import_id: "d3m0a001-0000-4000-8000-000000000001",
        case_id: "DEMO-CASE-01",
        original_filename: "demo_operator_b_export.xml",
        file_format: "xml", declared_media_type: "application/xml", detected_media_type: "application/xml",
        size_bytes: 96_320, sha256: sha("c3"), status: "received",
        received_at: "2026-11-07T09:12:00Z", received_by: "demo.analyst",
        total_rows: 0, accepted_rows: 0, rejected_rows: 0, duplicate_rows: 0,
        duplicate_of_file_id: null, error_code: null, error_message: null,
        processing_started_at: null, processing_completed_at: null,
      },
    ],
  },
  {
    import_id: "d3m0a002-0000-4000-8000-000000000002",
    case_id: "DEMO-CASE-01",
    status: "completed",
    file_count: 1,
    total_rows: 520, accepted_rows: 516, rejected_rows: 0, duplicate_rows: 4,
    created_at: "2026-11-06T15:40:00Z", started_at: "2026-11-06T15:40:02Z",
    completed_at: "2026-11-06T15:40:09Z",
    files: [
      {
        source_file_id: "d3m0f004-0000-4000-8000-000000000004",
        import_id: "d3m0a002-0000-4000-8000-000000000002",
        case_id: "DEMO-CASE-01",
        original_filename: "demo_tower_dump.csv",
        file_format: "csv", declared_media_type: "text/csv", detected_media_type: "text/plain",
        size_bytes: 88_004, sha256: sha("d4"), status: "completed",
        received_at: "2026-11-06T15:40:00Z", received_by: "demo.analyst",
        total_rows: 520, accepted_rows: 516, rejected_rows: 0, duplicate_rows: 4,
        duplicate_of_file_id: null, error_code: null, error_message: null,
        processing_started_at: "2026-11-06T15:40:02Z", processing_completed_at: "2026-11-06T15:40:09Z",
      },
    ],
  },
  {
    import_id: "d3m0a003-0000-4000-8000-000000000003",
    case_id: "DEMO-CASE-02",
    status: "failed",
    file_count: 1,
    total_rows: 0, accepted_rows: 0, rejected_rows: 0, duplicate_rows: 0,
    created_at: "2026-11-05T11:02:00Z", started_at: "2026-11-05T11:02:03Z",
    completed_at: "2026-11-05T11:02:04Z",
    files: [
      {
        source_file_id: "d3m0f005-0000-4000-8000-000000000005",
        import_id: "d3m0a003-0000-4000-8000-000000000003",
        case_id: "DEMO-CASE-02",
        original_filename: "demo_vendor_layout.csv",
        file_format: "csv", declared_media_type: "text/csv", detected_media_type: "text/plain",
        size_bytes: 12_870, sha256: sha("e5"), status: "failed",
        received_at: "2026-11-05T11:02:00Z", received_by: "demo.analyst",
        total_rows: 0, accepted_rows: 0, rejected_rows: 0, duplicate_rows: 0,
        duplicate_of_file_id: null, error_code: "NO_MAPPED_FIELDS",
        error_message: "No source column matches a contract field; provide a field mapping.",
        processing_started_at: "2026-11-05T11:02:03Z", processing_completed_at: "2026-11-05T11:02:04Z",
      },
    ],
  },
  {
    import_id: "d3m0a004-0000-4000-8000-000000000004",
    case_id: "DEMO-CASE-03",
    status: "pending",
    file_count: 2,
    total_rows: 0, accepted_rows: 0, rejected_rows: 0, duplicate_rows: 0,
    created_at: "2026-11-04T08:30:00Z", started_at: null, completed_at: null,
    files: [],
  },
];

export const DEMO_LATEST_IMPORT_ID = DEMO_IMPORTS[0].import_id;

const ISSUE_TEMPLATES: Array<Omit<ValidationIssue, "id" | "source_row_number" | "created_at">> = [
  { source_file_id: "d3m0f001-0000-4000-8000-000000000001", field_name: "duration_seconds",
    source_column: "duration_seconds", source_value: "-5", error_code: "INVALID_DURATION",
    severity: "error", message: "Expected a non-negative whole number of seconds." },
  { source_file_id: "d3m0f001-0000-4000-8000-000000000001", field_name: "timestamp",
    source_column: "timestamp", source_value: "07/11/2026 09:15", error_code: "INVALID_TIMESTAMP",
    severity: "error", message: "Expected an ISO 8601 date and time, e.g. 2026-10-01T09:00:00." },
  { source_file_id: "d3m0f001-0000-4000-8000-000000000001", field_name: "timestamp",
    source_column: "timestamp", source_value: "2026-11-07T09:15:00+05:30",
    error_code: "TIMESTAMP_OFFSET_UNSUPPORTED", severity: "error",
    message: "Timestamps with a UTC offset are not accepted until the timezone rule is agreed." },
  { source_file_id: "d3m0f001-0000-4000-8000-000000000001", field_name: "case_id",
    source_column: "case_id", source_value: "DEMO-CASE-99", error_code: "CASE_ID_MISMATCH",
    severity: "error", message: "case_id in the file differs from the import's case." },
  { source_file_id: "d3m0f001-0000-4000-8000-000000000001", field_name: null,
    source_column: null, source_value: null, error_code: "COLUMN_COUNT_MISMATCH",
    severity: "error", message: "Row has 16 values but the header has 15." },
];

export const DEMO_VALIDATION_ISSUES: ValidationIssue[] = [
  {
    id: "d3m0e000-warn", source_file_id: "d3m0f001-0000-4000-8000-000000000001",
    source_row_number: null, field_name: null, source_column: "vendor_notes",
    source_value: null, error_code: "UNMAPPED_COLUMN", severity: "warning",
    message: "Source column is not mapped to a contract field; its values are kept in source_values only.",
    created_at: "2026-11-07T09:12:21Z",
  },
  ...Array.from({ length: 41 }, (_, i): ValidationIssue => ({
    ...ISSUE_TEMPLATES[i % ISSUE_TEMPLATES.length],
    id: `d3m0e${String(i + 1).padStart(3, "0")}`,
    source_row_number: 14 + i * 27,
    created_at: "2026-11-07T09:12:21Z",
  })),
];

/** Synthetic preview of a source file for the mapping screen (first rows as read). */
export const DEMO_PREVIEW = {
  fileName: "demo_operator_a_week1.csv",
  columns: ["Record ID", "Caller", "Called", "Start Time", "Duration", "Type", "IMEI",
            "IMSI", "Cell", "LAC", "Network", "vendor_notes"],
  rows: [
    ["DEMO-R1", "1110000001", "1110000002", "2026-11-01T09:00:00", "240", "Outgoing", "DEMO-IMEI-1", "DEMO-IMSI-1", "DEMO-CELL-1", "101", "4G", ""],
    ["DEMO-R2", "1110000002", "1110000001", "2026-11-01 09:15:00", "180", "Incoming", "DEMO-IMEI-2", "DEMO-IMSI-2", "DEMO-CELL-1", "101", "4G", "n/a"],
    ["DEMO-R3", "1110000001", "1110000003", "01/11/2026 10:00", "120", "Outgoing", "DEMO-IMEI-1", "DEMO-IMSI-1", "DEMO-CELL-2", "101", "4G", ""],
    ["DEMO-R4", "1110000003", "1110000001", "2026-11-01T10:30:00", "-3", "Incoming", "DEMO-IMEI-3", "DEMO-IMSI-3", "DEMO-CELL-3", "102", "4G", ""],
    ["DEMO-R5", "1110000001", "1110000004", "2026-11-01T11:00:00+05:30", "90", "Outgoing", "DEMO-IMEI-1", "DEMO-IMSI-1", "DEMO-CELL-4", "102", "5G", ""],
  ],
};
