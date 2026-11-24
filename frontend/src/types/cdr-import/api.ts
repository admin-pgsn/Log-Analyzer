/**
 * Types mirroring the Developer 1 backend response schemas
 * (backend/app/schemas/imports.py, app/api/routes/meta.py). Keep in sync when integrating.
 */

export type ImportStatus = "pending" | "processing" | "completed" | "completed_with_errors" | "failed";
export type FileStatus =
  | "received"
  | "processing"
  | "completed"
  | "completed_with_errors"
  | "failed"
  | "rejected";
export type Severity = "error" | "warning";

export interface SourceFile {
  source_file_id: string;
  import_id: string;
  case_id: string;
  original_filename: string;
  file_format: "csv" | "xls" | "xlsx" | "xml";
  declared_media_type: string | null;
  detected_media_type: string | null;
  size_bytes: number;
  sha256: string;
  status: FileStatus;
  received_at: string;
  received_by: string | null;
  total_rows: number;
  accepted_rows: number;
  rejected_rows: number;
  duplicate_rows: number;
  duplicate_of_file_id: string | null;
  error_code: string | null;
  error_message: string | null;
  processing_started_at: string | null;
  processing_completed_at: string | null;
  declared_operator?: string | null;
  /** Options and mapping of the last processing attempt (file settings are reused on retry). */
  parse_options?: Record<string, unknown> | null;
}

export interface ImportSummary {
  import_id: string;
  case_id: string;
  status: ImportStatus;
  file_count: number;
  total_rows: number;
  accepted_rows: number;
  rejected_rows: number;
  duplicate_rows: number;
  created_at: string;
  started_at: string | null;
  completed_at: string | null;
  created_by?: string | null;
  operator?: string | null;
  format_override?: string | null;
  source_timezone?: string | null;
  date_from?: string | null;
  date_to?: string | null;
  date_range_mode?: "flag" | "exclude" | null;
}

export interface ImportBatch extends ImportSummary {
  files: SourceFile[];
  skipped?: SkippedFile[];
  /** "queued" / "running" while a background job of this import is waiting or in progress; null otherwise. */
  background_job?: string | null;
}

export interface ValidationIssue {
  id: string;
  source_file_id: string;
  source_row_number: number | null;
  field_name: string | null;
  source_column: string | null;
  source_value: string | null;
  error_code: string;
  severity: Severity;
  message: string;
  created_at: string;
}

export interface ImportOptions {
  allowed_file_extensions: string[];
  max_upload_size_mb: number;
  max_files_per_upload: number;
  contract_fields: string[];
  operators?: string[];
  format_overrides?: string[];
  date_range_modes?: string[];
  mappable_fields?: string[];
  required_fields?: string[];
  /** Deployment profile: rule for NEW canonical numbers and the source zone PROPOSED in the wizard. */
  msisdn_rule?: string;
  supported_msisdn_rules?: string[];
  default_source_timezone?: string;
  asn1_profiles?: Array<{ name: string; description: string; specification: string;
                          codec: string | null; framing: string | null; error: string | null }>;
}

export interface Page<T> {
  items: T[];
  total: number;
  limit: number;
  offset: number;
}

/** Options accepted by POST /imports/{id}/process. */
export interface ProcessRequest {
  /** {target: source column | null}; null = explicitly unmapped. */
  field_mapping?: Record<string, string | null>;
  csv_delimiter?: string;
  encoding?: string | null;
  sheet_name?: string | null;
  source_timezone?: string | null;
  /** true only after the analyst confirmed source_timezone (OPEN-06). */
  source_timezone_confirmed?: boolean;
  date_from?: string | null;
  date_to?: string | null;
  date_range_mode?: "flag" | "exclude";
  date_order?: "DMY" | "MDY" | null;
  asn1_profile?: string | null;
  header_row?: number;
}

/** GET /auth/me */
export interface Me {
  subject: string;
  authenticated: boolean;
  all_cases: boolean;
  case_ids: string[];
  roles: string[];
}

/** Files a processing call could not take (e.g. CASE_BUSY). */
export interface SkippedFile {
  source_file_id: string;
  code: string;
  message: string;
}

/** POST /imports/preview */
export interface PreviewIssue {
  code: string;
  severity: Severity;
  message: string;
  field_name: string | null;
  source_column: string | null;
  source_value: string | null;
}

export interface PreviewRow {
  row_number: number;
  status: "accepted" | "rejected";
  source_values: Record<string, string | null>;
  normalized: Record<string, unknown> | null;
  issues: PreviewIssue[];
}

export interface PreviewResponse {
  file_name: string;
  file_format: string;
  detected_media_type: string;
  size_bytes: number;
  sha256: string;
  columns: string[];
  suggested_mapping: Record<string, string | null>;
  effective_mapping: Record<string, string | null>;
  rows: PreviewRow[];
  rows_checked: number;
  accepted: number;
  rejected: number;
  warnings: number;
  blank_rows_skipped: number;
  truncated: boolean;
  parse_error: { code: string; message: string; row_number: number | null } | null;
  /** Targets filled by the shared auto-mapping rules (same as direct API processing). */
  auto_mapped?: Record<string, string>;
  /** Targets with several qualifying columns; none chosen (choose manually). */
  ambiguous_mappings?: Record<string, string[]>;
  /** Field-level value checks of the mapping; level "error" blocks the import. */
  mapping_checks?: MappingCheck[];
  timezone_summary?: TimezoneSummary;
}

export interface MappingCheck {
  level: "error" | "warning";
  code: string;
  field: string;
  column: string | null;
  message: string;
  samples: string[];
}

export interface TimezoneSummary {
  source_timezone: string | null;
  source_timezone_confirmed?: boolean;
  rows_with_timestamp: number;
  from_source_offset: number;
  converted_with_timezone: number;
  utc_not_derived: number;
  ambiguous_local_time: number;
  nonexistent_local_time: number;
  example: { local: string; utc: string; source: string } | null;
}
