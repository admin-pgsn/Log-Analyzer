import { ArrowLeft, Loader2, Play, RefreshCw, RotateCcw } from "lucide-react";
import { useEffect, useMemo, useState } from "react";
import { useNavigate, useParams } from "react-router";

import { GroupedIssues, ImportStatusBar } from "../../components/cdr-import/ImportStatus";
import {
  Card, DemoDataNotice, ErrorNotice, ImportStepper, InfoNotice, Loading, PageHeader,
} from "../../components/cdr-import/ui";
import { DEMO_LATEST_IMPORT_ID } from "../../demo/cdr-import/demoData";
import { useAsync } from "../../hooks/cdr-import/useAsync";
import { errorMessage } from "../../api/cdr-import/apiClient";
import {
  IS_DEMO_DATA, getImport, getImportOptions, getSourcePreview, previewFile, previewSourceFile, processImport,
  processSourceFile, uploadFiles,
} from "../../api/cdr-import/importsService";
import { type ImportSettings, fileKey, useAppState } from "../../state/cdr-import/AppState";
import { requestFromAttempt } from "../../lib/cdr-import/retryRequest";
import type { MappingCheck, ProcessRequest, SourceFile, TimezoneSummary } from "../../types/cdr-import/api";
import { assessReadiness, caseMismatchOf, type ReadinessActionId } from "../../lib/cdr-import/importReadiness";
import {
  applyAutoMatch, blockingChecks, duplicateColumns, suggestMapping, validatePreview,
} from "../../lib/cdr-import/previewValidation";

// Assigned by the system from the import, never read from a mapped column (#22, #23, #25).
const SYSTEM_FIELDS = new Set(["case_id", "import_id", "source_file"]);
const OPTIONAL_TARGETS = new Set(["call_direction", "service_type"]);

// Plain-language names and grouping of the CDR contract fields (display only; the field names sent are unchanged).
const FIELD_INFO: Record<string, string> = {
  a_party: "A-party (caller)", b_party: "B-party (called number)", timestamp: "Call start date and time",
  duration_seconds: "Duration in seconds", call_type: "Call type (voice, SMS, data)", imei: "IMEI (handset)",
  imsi: "IMSI (SIM)", tower_id: "Cell tower", lac: "LAC (location area code)", network_type: "Network type (2G / 3G / 4G / 5G)",
  operator: "Operator",
};
const FIELD_GROUPS: Array<{ title: string; fields: string[] }> = [
  { title: "Parties, time & call", fields: ["a_party", "b_party", "timestamp", "duration_seconds", "call_type"] },
  { title: "Device & network", fields: ["imei", "imsi", "tower_id", "lac", "network_type", "operator"] },
];

const EMPTY_MAPPING: Record<string, string | null> = Object.freeze({}) as Record<string, string | null>;

type Phase = "idle" | "uploading" | "processing";

interface ViewIssue { row: number | null; field: string | null; column: string | null; value: string | null;
                      code: string; reason: string; severity: "error" | "warning" }
interface PreviewView {
  fileName: string;
  columns: string[];
  rows: Array<{ number: number; values: string[]; rejected: boolean }>;
  issues: ViewIssue[];
  checked: number; accepted: number; rejected: number; warnings: number;
  truncated: boolean;
  parseError: string | null;
  suggested: Record<string, string | null>;
  effective: Record<string, string | null>;  // mapping the server applied in this preview
  checks: MappingCheck[];                     // field-level value checks (errors block the import)
  ambiguous: Record<string, string[]>;
  timezone: TimezoneSummary | null;
}

/** Explicit mapping for every target (null = deliberately unmapped), so the backend's
 * auto-mapping for direct API imports never overrides what the analyst chose here. */
export function explicitMapping(fields: string[], mapping: Record<string, string | null>) {
  return Object.fromEntries(fields.filter((f) => !SYSTEM_FIELDS.has(f)).map((f) => [f, mapping[f] || null]));
}

function requestFrom(settings: ImportSettings, fieldMapping?: Record<string, string | null>): ProcessRequest {
  const hasRange = Boolean(settings.dateFrom || settings.dateTo);
  return {
    csv_delimiter: settings.delimiter || ",",
    encoding: settings.encoding || null,
    sheet_name: settings.sheetName.trim() || null,
    asn1_profile: settings.asn1Profile || null,
    header_row: settings.headerRow || 1,
    source_timezone: settings.timezone || null,
    source_timezone_confirmed: Boolean(settings.timezone) && settings.timezoneConfirmed,
    date_from: settings.dateFrom || null,
    date_to: settings.dateTo || null,
    ...(hasRange ? { date_range_mode: settings.dateRangeMode } : {}),
    date_order: settings.dateOrder || null,
    ...(fieldMapping ? { field_mapping: fieldMapping } : {}),
  };
}

export { requestFromAttempt } from "../../lib/cdr-import/retryRequest";

const RETRYABLE = new Set(["failed", "received"]);

export function FieldMappingPage({ retry = false }: { retry?: boolean }) {
  const navigate = useNavigate();
  const {
    fileMappings, setFileMapping, fileOperators, draftFiles, settings, setSettings, selectedCase, setSelectedCase, cases,
    resetDraft,
  } = useAppState();
  const [fileIndex, setFileIndex] = useState(0);
  // Retry mode (/imports/:importId/remap): the preserved files of an existing import.
  const { importId = "" } = useParams();
  const [retryReload, setRetryReload] = useState(0);
  const retryImport = useAsync(() => (retry ? getImport(importId) : Promise.resolve(null)),
                               [retry, importId, retryReload]);
  const retryFiles = (retryImport.data?.files ?? []).filter((f) => RETRYABLE.has(f.status));
  const retryFile: SourceFile | undefined = retry
    ? retryFiles[Math.min(fileIndex, Math.max(0, retryFiles.length - 1))] : undefined;
  const currentFile = draftFiles[Math.min(fileIndex, Math.max(0, draftFiles.length - 1))];
  const currentKey = retry ? (retryFile ? `retry:${retryFile.source_file_id}` : "retry")
    : currentFile ? fileKey(currentFile) : "demo";
  const mapping = fileMappings[currentKey] ?? EMPTY_MAPPING;  // stable identity (no render loop)
  const setMapping = (m: Record<string, string | null>) => setFileMapping(currentKey, m);
  const { data: options, error: optionsError } = useAsync(getImportOptions, []);
  const targets = useMemo(
    () => options?.mappable_fields ?? options?.contract_fields ?? [], [options]);
  const [previewKey, setPreviewKey] = useState(0);
  const firstFile = currentFile;

  const preview = useAsync<PreviewView | null>(async () => {
    if (IS_DEMO_DATA) {
      const demo = await getSourcePreview(draftFiles, settings.delimiter, settings.encoding);
      if (!demo) return null;
      const current = Object.keys(mapping).length ? mapping : suggestMapping(targets, demo.columns);
      const local = validatePreview(demo.columns, demo.rows,
        Object.fromEntries(Object.entries(current).filter(([, v]) => v)) as Record<string, string>);
      const bad = new Set(local.map((i) => i.row));
      return {
        fileName: demo.fileName, columns: demo.columns,
        rows: demo.rows.map((values, i) => ({ number: i + 2, values, rejected: bad.has(i + 2) })),
        issues: local.map((i) => ({ row: i.row, field: i.field, column: current[i.field] ?? null, value: i.value,
                                    code: i.code, reason: i.reason, severity: "error" as const })),
        checked: demo.rows.length, accepted: demo.rows.length - bad.size, rejected: bad.size, warnings: 0,
        truncated: false, parseError: null, suggested: suggestMapping(targets, demo.columns),
        effective: current, checks: [], ambiguous: {}, timezone: null,
      };
    }
    if (!options) return null;
    const fieldMapping = Object.keys(mapping).length ? explicitMapping(targets, mapping) : undefined;
    let result;
    if (retry) {
      if (!retryFile) return null;
      result = await previewSourceFile(retryFile.source_file_id, requestFromAttempt(retryFile, fieldMapping));
    } else {
      if (!firstFile || !selectedCase) return null;
      result = await previewFile(selectedCase, firstFile, settings.format, requestFrom(settings, fieldMapping));
    }
    return {
      fileName: result.file_name, columns: result.columns,
      rows: result.rows.map((r) => ({ number: r.row_number, rejected: r.status === "rejected",
                                      values: result.columns.map((c) => r.source_values[c] ?? "") })),
      issues: result.rows.flatMap((r) => r.issues.map((i) => ({
        row: r.row_number, field: i.field_name, column: i.source_column, value: i.source_value,
        code: i.code, reason: i.message, severity: i.severity }))),
      checked: result.rows_checked, accepted: result.accepted, rejected: result.rejected,
      warnings: result.warnings, truncated: result.truncated,
      parseError: result.parse_error ? `${result.parse_error.code}: ${result.parse_error.message}` : null,
      suggested: result.suggested_mapping,
      effective: result.effective_mapping,  // what the server actually validated
      checks: result.mapping_checks ?? [],
      ambiguous: result.ambiguous_mappings ?? {},
      timezone: result.timezone_summary ?? null,
    };
  }, [previewKey, firstFile, selectedCase, options, retryFile?.source_file_id, settings.format, settings.delimiter, settings.encoding,
      settings.sheetName, settings.headerRow, settings.asn1Profile, settings.timezone, settings.timezoneConfirmed, settings.dateFrom, settings.dateTo, settings.dateRangeMode, settings.dateOrder,
      ...(IS_DEMO_DATA ? [mapping] : [])]);

  // Keep the last successful preview on screen when a re-validation fails (e.g. an invalid
  // mapping), so the analyst can correct the mapping; Start stays disabled until it passes.
  const [lastView, setLastView] = useState<PreviewView | null>(null);
  useEffect(() => { if (preview.data) setLastView(preview.data); }, [preview.data]);
  useEffect(() => { setLastView(null); }, [firstFile, selectedCase, retryFile?.source_file_id]);  // never show another file's preview
  const view = preview.data ?? lastView;
  const [autoMessage, setAutoMessage] = useState<string | null>(null);
  useEffect(() => {
    // First preview of a file: start from the server's suggestions (exact names, then
    // unambiguous aliases). If that differs from what the server just validated, re-validate
    // once automatically so the preview matches the mapping shown.
    if (view && targets.length && Object.keys(mapping).length === 0) {
      const editable = targets.filter((t) => !SYSTEM_FIELDS.has(t));
      const initial = Object.fromEntries(editable.map((t) => [t, view.suggested[t] ?? view.effective[t] ?? null]));
      setMapping(initial);
      if (!IS_DEMO_DATA && editable.some((t) => (initial[t] || null) !== (view.effective[t] || null))) {
        setPreviewKey((k) => k + 1);
      }
    }
  }, [view, targets.length]); // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => { setAutoMessage(null); }, [currentKey]);

  const [phase, setPhase] = useState<Phase>("idle");
  const [submitError, setSubmitError] = useState<string | null>(null);

  if (optionsError) return <ErrorNotice title="Could not load import options." message={optionsError} />;
  if (!options || (preview.loading && !view)) return <Loading />;

  const columns = view?.columns ?? [];
  const mappedColumns = new Set(Object.values(mapping).filter(Boolean));
  // Columns named like system fields are read by the system (case check / provenance).
  const unmappedColumns = columns.filter((c) => !mappedColumns.has(c) && !SYSTEM_FIELDS.has(c.trim().toLowerCase()));
  const invalidCell = new Set((view?.issues ?? []).filter((i) => i.severity === "error" && i.column)
    .map((i) => `${i.row}:${i.column}`));
  const contractTargets = targets.filter((t) => !OPTIONAL_TARGETS.has(t));
  const mappable = contractTargets.filter((f) => !SYSTEM_FIELDS.has(f));
  const mappedCount = mappable.filter((f) => mapping[f]).length;
  const sampleOf = (column?: string | null) =>
    column && view ? view.rows[0]?.values[columns.indexOf(column)] ?? "" : "";
  // The preview is valid only for the mapping the server validated; any change makes it stale.
  const stale = !IS_DEMO_DATA && view !== null && !preview.loading && targets
    .filter((t) => !SYSTEM_FIELDS.has(t))
    .some((t) => (mapping[t] || null) !== (view.effective[t] || null));
  const previewCurrent = IS_DEMO_DATA || (view !== null && !stale && !preview.loading && !preview.error && !view.parseError);
  const busy = phase !== "idle";
  const required = options.required_fields ?? [];
  const missingRequired = view ? required.filter((f) => !mapping[f]) : [];
  const hasSource = retry ? Boolean(retryFile) : IS_DEMO_DATA || (draftFiles.length > 0 && Boolean(selectedCase));
  // Never start or retry with a stale, failed or invalid preview: it must match the mapping.
  const duplicates = duplicateColumns(Object.fromEntries(
    Object.entries(mapping).filter(([t]) => !SYSTEM_FIELDS.has(t))));
  const usedTwice = new Set([...duplicates.values()].flat());
  const blocking = view ? blockingChecks(view.checks) : [];
  const checksFor = (field: string) => (view?.checks ?? []).filter((c) => c.field === field && c.column);
  // ONE status for the page (ready / ready with warnings / cannot import) built from everything the analyst sees:
  // mapping, preview rows, timezone. Start import is enabled exactly when the status is not "cannot import".
  const fileCase = view ? caseMismatchOf(view.issues, view.accepted, view.rejected) : null;
  const proposedZone = options.default_source_timezone ?? "";
  const readiness = assessReadiness({
    hasSource,
    missingRequired,
    duplicates: [...duplicates.values()],
    blocking: blocking.map((c) => c.message),
    previewCurrent,
    previewStale: stale,
    checked: view?.checked ?? 0,
    accepted: view?.accepted ?? 0,
    rejected: view?.rejected ?? 0,
    warnings: view?.warnings ?? 0,
    timezoneUnresolved: view?.timezone?.utc_not_derived ?? 0,
    timezoneToConfirm: settings.timezone || proposedZone,
    processingNow: retry || settings.processImmediately,
    retry,
    caseMismatch: fileCase
      ? { fileCase, importCase: selectedCase, canSwitch: cases.includes(fileCase) && fileCase !== selectedCase } : null,
  });
  const canStart = readiness.level !== "blocked";
  // For one render after the first preview arrives the mapping is still being filled in from the server's suggestions
  // (see the effect above); judging it then would flash wrong reasons ("map a_party", "preview out of date").
  const initialising = view !== null && !IS_DEMO_DATA && Object.keys(mapping).length === 0 && targets.length > 0;

  function runAction(id: ReadinessActionId) {
    if (id === "confirm-timezone") {
      const target = settings.timezone || proposedZone;
      if (target) setSettings({ ...settings, timezone: target, timezoneConfirmed: true });
    } else if (id === "switch-case" && fileCase) {
      setSelectedCase(fileCase);  // the preview re-runs for the new case by itself
    }
  }

  function setField(field: string, column: string) {
    setMapping({ ...mapping, [field]: column || null });
  }

  async function retryWithMapping() {
    if (!retryFile) return;
    setSubmitError(null);
    setPhase("processing");
    try {
      // Same preserved file, case, operator and history; only failed/received files are
      // processable (enforced by the backend), and duplicates are skipped row by row.
      await processSourceFile(retryFile.source_file_id,
                              requestFromAttempt(retryFile, explicitMapping(targets, mapping)));
      navigate(`/imports/${importId}/progress`, { state: { processError: null } });
    } catch (error) {
      setSubmitError(`Retry failed: ${errorMessage(error)}`);
      setRetryReload((k) => k + 1);  // the file status may have changed
    } finally {
      setPhase("idle");
    }
  }

  async function startImport() {
    if (retry) return retryWithMapping();
    if (IS_DEMO_DATA) {
      navigate(`/imports/${DEMO_LATEST_IMPORT_ID}/progress`);
      return;
    }
    setSubmitError(null);
    setPhase("uploading");
    let importId: string;
    let uploaded: Awaited<ReturnType<typeof uploadFiles>>;
    try {
      uploaded = await uploadFiles(selectedCase, draftFiles, {
        operator: settings.operator, format: settings.format,
        fileOperators: draftFiles.map((f) => fileOperators[fileKey(f)] ?? ""),
      });
      importId = uploaded.import_id;
    } catch (error) {
      setSubmitError(`Upload failed: ${errorMessage(error)}`);
      setPhase("idle");
      return;
    }
    // One request per file: its own mapping when the analyst mapped it, else name matching.
    const requests = draftFiles.map((f) => {
      const m = fileMappings[fileKey(f)];
      return requestFrom(settings, m && Object.keys(m).length ? explicitMapping(targets, m) : undefined);
    });
    const request = requests[0] ?? requestFrom(settings);
    const sameForAll = requests.every((r) => JSON.stringify(r) === JSON.stringify(request));
    let processError: string | null = null;
    if (settings.processImmediately) {
      setPhase("processing");
      try {
        if (sameForAll) {
          await processImport(importId, request);
        } else {
          // Multi-operator batch with different layouts: process each file with its own mapping.
          for (const [index, file] of uploaded.files.entries()) {
            await processSourceFile(file.source_file_id, requests[index] ?? request);
          }
        }
      } catch (error) {
        processError = errorMessage(error);
      }
    }
    resetDraft();
    // Evidence is committed by now; the progress screen shows status and allows retry.
    navigate(`/imports/${importId}/progress`, {
      state: { processError, pendingRequest: settings.processImmediately || !sameForAll ? null : request },
    });
  }

  const targetRow = (field: string) => {
    const system = SYSTEM_FIELDS.has(field);
    const column = mapping[field];
    return (
      <tr key={field}>
        <td><code>{field}</code>{required.includes(field) && (
          <span className="badge tone-danger" style={{ marginLeft: 6 }}>Required</span>)}
          {FIELD_INFO[field] && <span className="field-label">{FIELD_INFO[field]}</span>}</td>
        <td>
          {system ? <span className="cell-muted">Assigned by system</span> : (
            <select aria-label={`Source column for ${field}`} className="select select-sm"
                    value={column ?? ""} onChange={(e) => setField(field, e.target.value)}>
              <option value="">— Not mapped —</option>
              {columns.map((c) => <option key={c} value={c}>{c}</option>)}
            </select>
          )}
        </td>
        <td className="mono cell-muted">{system ? "—" : sampleOf(column) || "—"}</td>
        <td>
          {system ? <span className="badge tone-neutral">System</span>
            : usedTwice.has(field) ? <span className="badge tone-danger">Column used twice</span>
            : !column ? <span className="badge tone-warning">Unmapped</span>
            : stale ? <span className="badge tone-success">Mapped</span>
            : checksFor(field).some((c) => c.level === "error") ? <span className="badge tone-danger">Invalid values</span>
            : checksFor(field).length ? <span className="badge tone-warning">Check values</span>
            : <span className="badge tone-success">Mapped</span>}
          {!stale && column && checksFor(field).map((c) => (
            <div key={c.code} className="cell-muted" style={{ fontSize: 12, marginTop: 4, whiteSpace: "normal" }}
                 title={c.code}>
              {c.message}{c.samples.length > 0 && <> e.g. <code>{c.samples.join(", ")}</code></>}
            </div>
          ))}
        </td>
      </tr>
    );
  };

  return (
    <div className="mapping-page">
      <PageHeader
        title="Mapping & validation"
        description="Step 3 of 4 · Map source columns to the CDR fields and check how the first rows validate."
        crumbs={retry
          ? [{ label: "Data Import" }, { label: "Import History", to: "/imports" },
             { label: "Progress", to: `/imports/${importId}/progress` }, { label: "Correct mapping" }]
          : [{ label: "Data Import" }, { label: "Settings", to: "/import/settings" }, { label: "Mapping" }]}
        actions={!IS_DEMO_DATA && view && (
          <button className="btn" disabled={preview.loading || duplicates.size > 0} onClick={() => setPreviewKey((k) => k + 1)}
                  title={duplicates.size > 0 ? "Map each source column to one field first" : undefined}>
            <RefreshCw size={15} className={preview.loading ? "spin" : undefined} />Re-validate preview
          </button>
        )}
      />
      <ImportStepper current={2} />
      <DemoDataNotice />
      {retry && retryImport.error && <ErrorNotice title="Could not load the import." message={retryImport.error} />}
      {retry && retryFile && (
        <InfoNotice>
          Correcting the mapping of <strong>{retryFile.original_filename}</strong>
          {retryFile.error_code ? <> (failed: <code>{retryFile.error_code}</code>)</> : null}. The preserved original is
          re-read; file, case, operator and history are unchanged. Re-validate, then retry: only this file is processed
          and records already in the case are skipped as duplicates.
        </InfoNotice>
      )}
      {retry && retryFiles.length > 1 && (
        <div className="card" style={{ padding: "12px 18px", margin: "12px 0 18px", display: "flex", gap: 12, alignItems: "center" }}>
          <label htmlFor="retry-file" style={{ fontWeight: 600 }}>Failed file</label>
          <select id="retry-file" className="select select-sm" value={fileIndex}
                  onChange={(e) => setFileIndex(Number(e.target.value))}>
            {retryFiles.map((f, i) => <option key={f.source_file_id} value={i}>{f.original_filename}</option>)}
          </select>
        </div>
      )}
      {!retry && !IS_DEMO_DATA && draftFiles.length > 1 && (
        <div className="card" style={{ padding: "12px 18px", marginBottom: 18, display: "flex", gap: 12, alignItems: "center", flexWrap: "wrap" }}>
          <label htmlFor="mapping-file" style={{ fontWeight: 600 }}>File</label>
          <select id="mapping-file" className="select select-sm" value={fileIndex}
                  onChange={(e) => setFileIndex(Number(e.target.value))}>
            {draftFiles.map((f, i) => (
              <option key={fileKey(f)} value={i}>
                {f.name}{fileOperators[fileKey(f)] ? ` · ${fileOperators[fileKey(f)]}` : ""}
                {fileMappings[fileKey(f)] ? " (mapped)" : ""}
              </option>))}
          </select>
          <button className="btn btn-sm" disabled={!Object.keys(mapping).length}
                  onClick={() => draftFiles.forEach((f) => setFileMapping(fileKey(f), mapping))}>
            Apply this mapping to all files
          </button>
          <span className="cell-muted" style={{ fontSize: 12 }}>Each file is previewed and mapped separately; files you don't map use name matching.</span>
        </div>
      )}
      {preview.error && <ErrorNotice title="Preview failed." message={preview.error} />}
      {view?.parseError && <ErrorNotice title="The file could not be fully read." message={view.parseError} />}
      {submitError && <ErrorNotice title="Import not started." message={submitError} />}
      {autoMessage && <InfoNotice>{autoMessage}</InfoNotice>}
      {!stale && view && Object.keys(view.ambiguous).length > 0 && (
        <InfoNotice>
          Not auto-mapped because several columns qualify:{" "}
          {Object.entries(view.ambiguous).map(([t, cols]) => `${t} (${cols.join(", ")})`).join("; ")}. Choose manually.
        </InfoNotice>
      )}
      {!stale && view?.timezone && view.timezone.rows_with_timestamp > 0 && <TimezoneNotice summary={view.timezone} />}
      {!view ? (
        <InfoNotice>
          {retry ? (retryImport.loading ? "Loading…" : "This import has no failed files to retry.")
            : draftFiles.length === 0 ? "No files selected. Go back to Upload to choose files."
            : !selectedCase ? "Select a case to preview the file." : "Preview not available."}
        </InfoNotice>
      ) : (
        <>
          {!initialising && <ImportStatusBar
            readiness={readiness}
            dimmed={stale}
            onAction={runAction}
            counts={[
              { label: "Fields mapped", value: `${mappedCount} / ${mappable.length}` },
              { label: "Rows checked", value: `${view.checked}${view.truncated ? "+" : ""}` },
              { label: "Valid records", value: view.accepted },
              { label: "Rows rejected", value: view.rejected },
              { label: IS_DEMO_DATA ? "Unmapped columns" : "Warnings", value: IS_DEMO_DATA ? unmappedColumns.length : view.warnings },
            ]}
          />}
          <div className="grid mapping-grid">
            <Card
              title="Field mapping"
              hint={`Source: ${view.fileName}`}
              actions={
                <button className="btn btn-sm" onClick={() => {
                  const result = applyAutoMatch(targets.filter((t) => !SYSTEM_FIELDS.has(t)), mapping, view.suggested);
                  setMapping(result.mapping);
                  setAutoMessage(result.filled.length
                    ? `Auto-match mapped ${result.filled.join(", ")}. Existing mappings were kept. Re-validate the preview.`
                    : "Auto-match found no further unambiguous matches. Existing mappings were kept.");
                }}>
                  <RotateCcw size={14} />Auto-match
                </button>
              }
              flush
            >
              <div className="table-wrap">
                <table className="table">
                  <thead><tr><th>Target field</th><th>Source column</th><th>Sample value</th><th>Status</th></tr></thead>
                  <tbody>
                    {FIELD_GROUPS.map((g) => {
                      const rows = g.fields.filter((f) => contractTargets.includes(f));
                      return rows.length ? [
                        <tr key={`g-${g.title}`} className="group-row"><td colSpan={4}>{g.title}</td></tr>,
                        ...rows.map(targetRow),
                      ] : null;
                    })}
                    {contractTargets.some((t) => !FIELD_GROUPS.some((g) => g.fields.includes(t))) && (
                      <tr className="group-row"><td colSpan={4}>Assigned by the system</td></tr>
                    )}
                    {contractTargets.filter((t) => !FIELD_GROUPS.some((g) => g.fields.includes(t))).map(targetRow)}
                    {targets.some((t) => OPTIONAL_TARGETS.has(t)) && (
                      <tr><td colSpan={4} className="cell-muted" style={{ fontSize: 12, background: "#f8fafc" }}>
                        Optional: map only if the source has its own direction or service column. Otherwise both
                        are taken from explicit words in <code>call_type</code> and never guessed.
                      </td></tr>
                    )}
                    {targets.filter((t) => OPTIONAL_TARGETS.has(t)).map(targetRow)}
                  </tbody>
                </table>
              </div>
            </Card>

            <div className="stack">
              <Card title="Validation results"
                    hint={stale ? "Outdated: re-validate to check the current mapping"
                      : IS_DEMO_DATA ? "Indicative local preview" : "Server-side preview with the processing rules"}>
                {view.issues.length === 0 ? (
                  <div className="empty" style={{ padding: 16 }}>No problems found in the preview rows.</div>
                ) : (
                  <GroupedIssues issues={view.issues} />
                )}
              </Card>
              {unmappedColumns.length > 0 && (
                <InfoNotice>
                  Unmapped columns are kept in each record's original values but not normalized:{" "}
                  {unmappedColumns.join(", ")}.
                </InfoNotice>
              )}
            </div>
          </div>

          <div style={{ marginTop: 18 }}>
            <Card title="Preview rows" hint="Values as read from the source; cells with errors highlighted" flush>
              <div className="table-wrap">
                <table className="table nowrap">
                  <thead><tr><th className="num">Row</th>{columns.map((c) => <th key={c}>{c}</th>)}</tr></thead>
                  <tbody>
                    {view.rows.map((row) => (
                      <tr key={row.number}>
                        <td className="num cell-muted">{row.number}</td>
                        {row.values.map((value, col) => (
                          <td key={col} className={invalidCell.has(`${row.number}:${columns[col]}`) ? "cell-invalid" : undefined}>
                            {value || <span className="cell-muted">—</span>}
                          </td>
                        ))}
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </Card>
          </div>
        </>
      )}

      <div className="action-bar">
        <span className="action-why" role="note">
          {view && !initialising && !canStart && !busy ? `Start import is disabled: ${readiness.reasons[0]?.short ?? "see the status above"}.` : ""}
        </span>
        <div className="actions end">
        <button className="btn" disabled={busy}
                onClick={() => navigate(retry ? `/imports/${importId}/progress` : "/import/settings")}>
          <ArrowLeft size={16} />Back
        </button>
        <button className="btn btn-primary" disabled={!canStart || busy} onClick={startImport}
                title={!previewCurrent ? "Re-validate the preview with the current mapping first" : undefined}>
          {busy ? <Loader2 size={15} className="spin" /> : <Play size={15} />}
          {phase === "uploading" ? "Uploading…" : phase === "processing" ? "Processing…"
            : retry ? "Retry with this mapping" : "Start import"}
        </button>
        </div>
      </div>
    </div>
  );
}

/** How the sampled timestamps get their UTC value; never guessed. Missing-timezone problems are reported by the status bar. */
function TimezoneNotice({ summary }: { summary: TimezoneSummary }) {
  const dst = summary.ambiguous_local_time + summary.nonexistent_local_time;
  const parts: string[] = [];
  if (summary.converted_with_timezone) {
    parts.push(`${summary.converted_with_timezone} local time(s) converted from ${summary.source_timezone} to UTC`
      + (summary.example ? ` (e.g. ${summary.example.local} → ${summary.example.utc})` : ""));
  }
  if (summary.from_source_offset) parts.push(`${summary.from_source_offset} with a UTC offset in the value`);
  if (dst) parts.push(`${dst} fall in a daylight-saving change (ambiguous or non-existent); their UTC stays empty`);
  if (parts.length === 0) return null;
  const text = `Timezone: ${parts.join("; ")}.`;
  return dst
    ? <div className="notice notice-demo" role="note" style={{ marginBottom: 12 }}><span>{text}</span></div>
    : <InfoNotice>{text}</InfoNotice>;
}
