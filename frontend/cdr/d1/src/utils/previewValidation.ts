/**
 * Indicative client-side checks for the mapping preview. They mirror the backend's
 * current normalization rules (backend/app/services/normalization_service.py) so the
 * preview matches what processing will report. The backend remains authoritative.
 */

export interface PreviewIssue {
  row: number;
  field: string;
  value: string;
  code: string;
  reason: string;
}

const ISO_OFFSET = /(Z|[+-]\d{2}:?\d{2})$/i;
const ISO_DATETIME = /^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}(:\d{2}(\.\d{1,6})?)?$/;

export function checkTimestamp(raw: string): { code: string; reason: string } | null {
  const value = raw.trim();
  if (!value) return null;
  const withoutOffset = value.replace(ISO_OFFSET, "");
  if (!ISO_DATETIME.test(withoutOffset)) {
    return { code: "INVALID_TIMESTAMP",
             reason: "Expected an ISO 8601 date and time, e.g. 2026-10-01T09:00:00." };
  }
  return null;  // offsets (…+05:30 / …Z) are accepted and converted to UTC by the backend
}

export function checkDuration(raw: string): { code: string; reason: string } | null {
  const value = raw.trim();
  if (!value) return null;
  if (!/^\d+$/.test(value) || Number(value) > 2_147_483_647) {
    return { code: "INVALID_DURATION", reason: "Expected a non-negative whole number of seconds." };
  }
  return null;
}

/** Validate preview rows given {contract field: source column}. Row numbers are file
 * lines (header = line 1), matching the backend's CSV row numbering. */
export function validatePreview(
  columns: string[],
  rows: string[][],
  mapping: Record<string, string>,
): PreviewIssue[] {
  const issues: PreviewIssue[] = [];
  const checks: Record<string, (v: string) => { code: string; reason: string } | null> = {
    timestamp: checkTimestamp,
    duration_seconds: checkDuration,
  };
  rows.forEach((row, index) => {
    for (const [field, check] of Object.entries(checks)) {
      const column = mapping[field];
      if (!column) continue;
      const value = row[columns.indexOf(column)] ?? "";
      const problem = check(value);
      if (problem) issues.push({ row: index + 2, field, value, ...problem });
    }
  });
  return issues;
}

/** Default mapping: same name after trimming/case-folding (backend identity rule). */
export function suggestMapping(fields: string[], columns: string[]): Record<string, string> {
  const byKey = new Map(columns.map((c) => [c.replace(/[\ufeff\u200b-\u200d\u2060]/g, "").trim().toLowerCase(), c]));
  const mapping: Record<string, string> = {};
  for (const field of fields) {
    const match = byKey.get(field);
    if (match) mapping[field] = match;
  }
  return mapping;
}

export interface AutoMatchResult {
  mapping: Record<string, string | null>;
  filled: string[];  // targets that received a suggestion
}

/**
 * Auto-match: fill only targets that are still unmapped, from the server's suggestions.
 * Existing (manual) mappings are never overwritten, and a suggested column that another
 * target already uses is skipped, so no column is mapped twice.
 */
export function applyAutoMatch(
  targets: string[],
  current: Record<string, string | null>,
  suggested: Record<string, string | null>,
): AutoMatchResult {
  const mapping: Record<string, string | null> = {};
  for (const t of targets) mapping[t] = current[t] || null;
  const used = new Set(Object.values(mapping).filter(Boolean) as string[]);
  const filled: string[] = [];
  for (const t of targets) {
    const column = suggested[t];
    if (mapping[t] || !column || used.has(column)) continue;
    mapping[t] = column;
    used.add(column);
    filled.push(t);
  }
  return { mapping, filled };
}

/** Columns chosen for more than one target (the backend refuses such a mapping). */
export function duplicateColumns(mapping: Record<string, string | null>): Map<string, string[]> {
  const byColumn = new Map<string, string[]>();
  for (const [target, column] of Object.entries(mapping)) {
    if (!column) continue;
    const key = column.replace(/[\ufeff\u200b-\u200d\u2060]/g, "").trim().toLowerCase();
    byColumn.set(key, [...(byColumn.get(key) ?? []), target]);
  }
  return new Map([...byColumn].filter(([, targets]) => targets.length > 1));
}

/** Mapping checks that must block the import (value type mismatch, required field missing). */
export function blockingChecks<T extends { level: string }>(checks: T[] | undefined): T[] {
  return (checks ?? []).filter((c) => c.level === "error");
}

export interface FileSettingsRelevance { encoding: boolean; delimiter: boolean; sheet: boolean; headerRow: boolean }

/**
 * Which file settings apply to the selected files/format: CSV → encoding, delimiter, header row;
 * XML and IPDR/XML → encoding; XLS/XLSX → worksheet, header row; ASN.1 → none (its profile is
 * chosen separately). Unknown (no files yet) → show all.
 */
export function relevantFileSettings(format: string, extensions: string[]): FileSettingsRelevance {
  const kinds = new Set(format === "auto" ? extensions.map((e) => e.toLowerCase()) : [format]);
  if (kinds.size === 0) return { encoding: true, delimiter: true, sheet: true, headerRow: true };
  const csv = kinds.has("csv"), xml = kinds.has("xml") || kinds.has("ipdr"),
    excel = kinds.has("xls") || kinds.has("xlsx");
  return { encoding: csv || xml, delimiter: csv, sheet: excel, headerRow: csv || excel };
}
