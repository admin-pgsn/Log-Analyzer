import type { ImportBatch, ProcessRequest, SourceFile } from "../../types/cdr-import/api";

/**
 * Retry request for a file: the failed attempt's own file settings (encoding, delimiter, sheet,
 * header row, ASN.1 profile, timezone, date order, date range). Pass `fieldMapping` to correct
 * the mapping (Correct mapping & retry); omit it to reuse the attempt's mapping unchanged.
 */
export function requestFromAttempt(file: SourceFile, fieldMapping?: Record<string, string | null>): ProcessRequest {
  const po = (file.parse_options ?? {}) as Record<string, unknown>;
  const str = (k: string, from: Record<string, unknown> = po) =>
    (typeof from[k] === "string" && from[k] ? (from[k] as string) : null);
  const provenance = (po.format_provenance ?? {}) as Record<string, unknown>;
  const hasRange = Boolean(str("date_from") || str("date_to"));
  return {
    csv_delimiter: str("csv_delimiter") ?? ",",
    encoding: str("encoding"),
    sheet_name: str("sheet_name"),
    asn1_profile: str("asn1_profile") ?? str("asn1_profile", provenance),
    header_row: typeof po.header_row === "number" ? po.header_row : 1,
    source_timezone: str("source_timezone"),
    // A retry re-submits the attempt's recorded confirmation (never a new default).
    source_timezone_confirmed: po.source_timezone_confirmed === true && Boolean(str("source_timezone")),
    date_from: str("date_from"),
    date_to: str("date_to"),
    date_order: (str("date_order") as "DMY" | "MDY" | null),
    ...(hasRange && str("date_range_mode") ? { date_range_mode: str("date_range_mode") as "flag" | "exclude" } : {}),
    ...(fieldMapping ? { field_mapping: fieldMapping } : {}),
  };
}

/** The mapping the attempt actually used (explicit nulls kept), for an unchanged retry. */
export function attemptMapping(file: SourceFile): Record<string, string | null> | undefined {
  const mapping = (file.parse_options ?? {}) as { field_mapping?: Record<string, string | null> };
  return mapping.field_mapping && Object.keys(mapping.field_mapping).length ? mapping.field_mapping : undefined;
}

/** Files the Progress page may retry: failed or never processed. */
export function retryableFiles(batch: ImportBatch): SourceFile[] {
  return batch.files.filter((f) => f.status === "failed" || f.status === "received");
}

/**
 * Imports recorded before 2026-11-08 used overlapping counts (a duplicate was also counted as
 * accepted and stored). Their stored counts are kept as recorded; this only flags them.
 */
export function countsOverlap(item: { total_rows: number; accepted_rows: number; rejected_rows: number;
                                       duplicate_rows: number }): boolean {
  return item.accepted_rows + item.rejected_rows + item.duplicate_rows > item.total_rows;
}
