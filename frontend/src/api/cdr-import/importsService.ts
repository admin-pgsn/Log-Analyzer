/**
 * Data access for the Developer 1 screens.
 *
 * - Default: calls the Developer 1 backend (VITE_API_BASE_URL, or the same origin).
 * - Demo mode only when VITE_DEMO_MODE=true (UI development/tests): synthetic data from
 *   src/demo/demoData.ts, and every data screen shows the "Demonstration data" banner.
 * Pages depend only on these functions and the types in src/types/api.ts.
 */
import {
  DEMO_ANALYST, DEMO_CASES, DEMO_IMPORTS, DEMO_IMPORT_OPTIONS, DEMO_PREVIEW, DEMO_VALIDATION_ISSUES,
} from "../../demo/cdr-import/demoData";
import type {
  ImportBatch, ImportOptions, ImportSummary, Me, Page, PreviewResponse, ProcessRequest, SourceFile,
  ValidationIssue,
} from "../../types/cdr-import/api";
import { previewCsvFile, type SourcePreview } from "../../lib/cdr-import/csvPreview";
import { fileExtension } from "../../lib/cdr-import/format";
import { API_BASE_URL, ApiError, apiBlob, apiRequest } from "./apiClient";

export const IS_DEMO_DATA = import.meta.env.VITE_DEMO_MODE === "true";
void API_BASE_URL; // base URL handled by apiClient; empty = same origin

const demo = <T,>(value: T): Promise<T> =>
  new Promise((resolve) => setTimeout(() => resolve(structuredClone(value)), 120));

/** GET /auth/me */
export function getMe(): Promise<Me> {
  if (IS_DEMO_DATA) {
    return demo({ subject: DEMO_ANALYST.name, authenticated: false, all_cases: false,
                  case_ids: DEMO_CASES, roles: [] });
  }
  return apiRequest<Me>("/auth/me");
}

/** GET /meta/import-options */
export function getImportOptions(): Promise<ImportOptions> {
  if (IS_DEMO_DATA) return demo(DEMO_IMPORT_OPTIONS);
  return apiRequest<ImportOptions>("/meta/import-options");
}

/** GET /imports (newest first; up to 500 for client-side filtering) */
export async function listImports(): Promise<ImportSummary[]> {
  if (IS_DEMO_DATA) return demo(DEMO_IMPORTS.map(({ files: _files, ...summary }) => summary));
  const page = await apiRequest<Page<ImportSummary>>("/imports?limit=500");
  return page.items;
}

/** GET /imports/{import_id}; null when not found or not visible to the caller. */
export async function getImport(importId: string): Promise<ImportBatch | null> {
  if (IS_DEMO_DATA) return demo(DEMO_IMPORTS.find((i) => i.import_id === importId) ?? null);
  try {
    return await apiRequest<ImportBatch>(`/imports/${encodeURIComponent(importId)}`);
  } catch (error) {
    if (error instanceof ApiError && (error.status === 404 || error.status === 422)) return null;
    throw error;
  }
}

export interface CustodyLog {
  source_file_id: string;
  chain_valid: boolean;
  events: Array<{
    sequence_number: number; event_type: string; occurred_at: string;
    sha256_observed?: string | null; details?: { expected_sha256?: string; requested_by?: string } | null;
  }>;
}

/** POST /source-files/{id}/verify-integrity: re-hash the preserved original; the result is recorded in the custody chain. */
export interface IntegrityCheck {
  source_file_id: string; intact: boolean; expected_sha256: string; observed_sha256: string;
  verified_at: string; custody_sequence_number: number | null;
}

export function verifyIntegrity(sourceFileId: string): Promise<IntegrityCheck> {
  if (IS_DEMO_DATA) return Promise.reject(new Error("Integrity checks need a configured backend."));
  return apiRequest<IntegrityCheck>(`/source-files/${encodeURIComponent(sourceFileId)}/verify-integrity`, { method: "POST" });
}

/** GET /source-files/{id}/custody-events (read-only); null in demonstration mode or when unavailable. */
export async function getCustodyLog(sourceFileId: string): Promise<CustodyLog | null> {
  if (IS_DEMO_DATA) return null;
  try {
    return await apiRequest<CustodyLog>(`/source-files/${encodeURIComponent(sourceFileId)}/custody-events`);
  } catch (error) {
    if (error instanceof ApiError && [403, 404, 422].includes(error.status)) return null;
    throw error;
  }
}

/** GET /imports/{import_id}/errors, all pages. */
export async function listValidationIssues(importId: string): Promise<ValidationIssue[]> {
  if (IS_DEMO_DATA) {
    const batch = DEMO_IMPORTS.find((i) => i.import_id === importId);
    const fileIds = new Set(batch?.files.map((f) => f.source_file_id) ?? []);
    return demo(DEMO_VALIDATION_ISSUES.filter((issue) => fileIds.has(issue.source_file_id)));
  }
  const all: ValidationIssue[] = [];
  for (let offset = 0; ; offset += 500) {
    const page = await apiRequest<Page<ValidationIssue>>(
      `/imports/${encodeURIComponent(importId)}/errors?limit=500&offset=${offset}`);
    all.push(...page.items);
    if (all.length >= page.total || page.items.length === 0) return all;
  }
}

export interface UploadOptions {
  operator?: string;
  /** "auto" or a format; the backend still validates content against it. */
  format?: string;
  /** Per-file operator in upload order ("" = use `operator`). */
  fileOperators?: string[];
}

/** POST /imports (multipart). Evidence intake only; processing is a separate call. */
export function uploadFiles(caseId: string, files: File[], options: UploadOptions = {}): Promise<ImportBatch> {
  if (IS_DEMO_DATA) return Promise.reject(new Error("Uploads need a configured backend (VITE_API_BASE_URL)."));
  const form = new FormData();
  form.append("case_id", caseId);
  if (options.operator?.trim()) form.append("operator", options.operator.trim());
  if (options.format && options.format !== "auto") form.append("format", options.format);
  if (options.fileOperators?.some((o) => o.trim())) {
    options.fileOperators.forEach((o) => form.append("file_operators", o.trim()));
  }
  files.forEach((file) => form.append("files", file, file.name));
  form.append("process", "false");
  return apiRequest<ImportBatch>("/imports", { method: "POST", body: form });
}

/** POST /imports/{import_id}/process?background=true: queues the processing (or retry) of received/failed files and answers at once;
 *  the import's `status` and `background_job` show the progress (poll getImport). */
export function processImport(importId: string, request: ProcessRequest = {}): Promise<ImportBatch> {
  if (IS_DEMO_DATA) return Promise.reject(new Error("Processing needs a configured backend."));
  return apiRequest<ImportBatch>(`/imports/${encodeURIComponent(importId)}/process?background=true`,
                                 { method: "POST", json: request });
}

/** POST /source-files/{id}/process?background=true: queue one file's processing or retry with its own options (answers at once). */
export function processSourceFile(sourceFileId: string, request: ProcessRequest = {}): Promise<SourceFile> {
  if (IS_DEMO_DATA) return Promise.reject(new Error("Processing needs a configured backend."));
  return apiRequest<SourceFile>(`/source-files/${encodeURIComponent(sourceFileId)}/process?background=true`,
                                { method: "POST", json: request });
}

/**
 * Column preview for the mapping screen: parsed locally from the first selected CSV
 * file (the backend has no preview endpoint). Returns null when no CSV is selected.
 */
export async function getSourcePreview(
  files: File[], delimiter: string, encoding: string,
): Promise<SourcePreview | null> {
  if (IS_DEMO_DATA) return demo(DEMO_PREVIEW);
  const csv = files.find((f) => fileExtension(f.name) === "csv");
  return csv ? previewCsvFile(csv, delimiter, encoding) : null;
}

/** POST /imports/preview: server-side parse + validation of the first rows (nothing stored). */
/** Preview a preserved source file (e.g. a failed one) with a corrected mapping; read-only. */
export function previewSourceFile(sourceFileId: string, request: ProcessRequest, maxRows = 20): Promise<PreviewResponse> {
  if (IS_DEMO_DATA) return Promise.reject(new Error("Preview of stored files needs a configured backend."));
  return apiRequest<PreviewResponse>(
    `/source-files/${encodeURIComponent(sourceFileId)}/preview?max_rows=${maxRows}`, { method: "POST", json: request });
}

export function previewFile(
  caseId: string, file: File, format: string, request: ProcessRequest, maxRows = 20,
): Promise<PreviewResponse> {
  const form = new FormData();
  form.append("case_id", caseId);
  form.append("file", file, file.name);
  if (format && format !== "auto") form.append("format", format);
  form.append("options", JSON.stringify(request));
  form.append("max_rows", String(maxRows));
  return apiRequest<PreviewResponse>("/imports/preview", { method: "POST", body: form });
}

/** GET /imports/{id}/errors/export: server-generated CSV (all findings, formula-safe). */
export function exportValidationIssues(
  importId: string, params: { severity?: string; sourceFileId?: string; errorCode?: string; q?: string } = {},
): Promise<Blob> {
  const query = new URLSearchParams();
  if (params.severity) query.set("severity", params.severity);
  if (params.sourceFileId) query.set("source_file_id", params.sourceFileId);
  if (params.errorCode) query.set("error_code", params.errorCode);
  if (params.q?.trim()) query.set("q", params.q.trim());
  const suffix = query.toString() ? `?${query}` : "";
  return apiBlob(`/imports/${encodeURIComponent(importId)}/errors/export${suffix}`);
}

// --- Server-side history and errors (PostgreSQL filters + pagination) -------------------

export interface ImportQuery {
  caseId?: string; status?: string; operator?: string; createdFrom?: string; createdTo?: string;
  q?: string; limit: number; offset: number;
}

const params = (entries: Record<string, string | number | undefined>) => {
  const query = new URLSearchParams();
  Object.entries(entries).forEach(([k, v]) => { if (v !== undefined && v !== "") query.set(k, String(v)); });
  return query.toString();
};

const pageOf = <T,>(items: T[], limit: number, offset: number): Page<T> =>
  ({ items: items.slice(offset, offset + limit), total: items.length, limit, offset });

/** GET /imports with filters and pagination. */
export async function searchImports(query: ImportQuery): Promise<Page<ImportSummary>> {
  if (IS_DEMO_DATA) {
    const term = (query.q ?? "").trim().toLowerCase();
    const all = (await listImports()).filter((i) =>
      (!query.caseId || i.case_id === query.caseId) && (!query.status || i.status === query.status)
      && (!query.operator || i.operator === query.operator)
      && (!term || i.import_id.toLowerCase().startsWith(term) || i.case_id.toLowerCase().includes(term))
      && (!query.createdFrom || i.created_at.slice(0, 10) >= query.createdFrom)
      && (!query.createdTo || i.created_at.slice(0, 10) <= query.createdTo));
    return pageOf(all, query.limit, query.offset);
  }
  return apiRequest<Page<ImportSummary>>(`/imports?${params({
    case_id: query.caseId, status: query.status, operator: query.operator, created_from: query.createdFrom,
    created_to: query.createdTo, q: query.q?.trim(), limit: query.limit, offset: query.offset })}`);
}

/** GET /meta/import-operators */
export async function listImportOperators(): Promise<string[]> {
  if (IS_DEMO_DATA) {
    return [...new Set((await listImports()).map((i) => i.operator).filter((o): o is string => Boolean(o)))].sort();
  }
  return apiRequest<string[]>("/meta/import-operators");
}

export interface IssueQuery {
  sourceFileId?: string; severity?: string; errorCode?: string; q?: string; limit: number; offset: number;
}

/** GET /imports/{id}/errors with filters and pagination. */
export async function searchValidationIssues(importId: string, query: IssueQuery): Promise<Page<ValidationIssue>> {
  if (IS_DEMO_DATA) {
    const term = (query.q ?? "").trim().toLowerCase();
    const all = (await listValidationIssues(importId)).filter((i) =>
      (!query.sourceFileId || i.source_file_id === query.sourceFileId) && (!query.severity || i.severity === query.severity)
      && (!query.errorCode || i.error_code === query.errorCode)
      && (!term || [i.field_name, i.source_column, i.source_value, i.message, i.error_code, String(i.source_row_number ?? "")]
        .some((v) => v?.toLowerCase().includes(term))));
    return pageOf(all, query.limit, query.offset);
  }
  return apiRequest<Page<ValidationIssue>>(`/imports/${encodeURIComponent(importId)}/errors?${params({
    source_file_id: query.sourceFileId, severity: query.severity, error_code: query.errorCode, q: query.q?.trim(),
    limit: query.limit, offset: query.offset })}`);
}

export interface ErrorSummary {
  total: number; errors: number; warnings: number; rejected_rows: number;
  by_code: Array<{ error_code: string; severity: string; count: number }>;
}

/** GET /imports/{id}/errors/summary */
export async function getErrorSummary(importId: string): Promise<ErrorSummary> {
  if (IS_DEMO_DATA) {
    const all = await listValidationIssues(importId);
    const counts = new Map<string, { error_code: string; severity: string; count: number }>();
    all.forEach((i) => {
      const key = `${i.error_code}|${i.severity}`;
      counts.set(key, { error_code: i.error_code, severity: i.severity, count: (counts.get(key)?.count ?? 0) + 1 });
    });
    const errors = all.filter((i) => i.severity === "error");
    return { total: all.length, errors: errors.length, warnings: all.length - errors.length,
             rejected_rows: new Set(errors.map((i) => `${i.source_file_id}:${i.source_row_number}`)).size,
             by_code: [...counts.values()] };
  }
  return apiRequest<ErrorSummary>(`/imports/${encodeURIComponent(importId)}/errors/summary`);
}
