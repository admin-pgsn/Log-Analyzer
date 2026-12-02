/**
 * D3-01 Tower import & master data (tower data is not case data).
 *
 * API (docs/D3_PHASE1_API.md, D3-01): POST /towers/import (raw text/csv or XLSX body, parameters in the
 * query string), GET /towers/imports[/{id}[/errors]], POST /towers/imports/{id}/release|reject,
 * GET /towers (filters, keyset paging), GET /towers/{id}[/history|/verifications],
 * GET /towers/history?logical_key= (version history of the selected logical tower; /{id}/history is
 * only a fallback), POST /towers/{id}/verifications. The server decides every permission (403 ->
 * "Not permitted").
 */
import { useCallback, useEffect, useId, useState } from "react";

import type { FetchLike } from "../../api/cdr-location/client";
import { query, seg } from "../../api/cdr-location/request";
import { useApiCall } from "../../api/cdr-location/useApiCall";
import { CallStatus, EmptyState, FormProblem } from "../../components/cdr-location/ApiStatus";
import { asArray, asRecord, batchCountsText, batchStatusText, coords, isRef, isUuid, shortWhen, text } from "../../components/cdr-location/format";
import { SafeForm, toIsoWithOffset } from "../../components/cdr-location/forms";
import { ServerNotices, ServingTowerNotice } from "../../components/cdr-location/Notices";
import { LazyMapShell } from "../../components/cdr-location/map/LazyMapShell";
import { osmByDefault } from "../../components/cdr-location/map/openMap";
import type { MapPoint } from "../../components/cdr-location/map/MapShell";

const API = "/api/cdr/towers";
export const MAX_CSV_BYTES = 20 * 1024 * 1024;
const UPLOAD_TIMEOUT_MS = 120_000;
const SHOWN_BATCHES = 5; // the newest imports shown at first; the rest on request
const SAFE_FILENAME = /^[A-Za-z0-9 _().-]{1,196}\.(csv|xlsx)$/i;
export const XLSX_MEDIA_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet";

/** Media type sent for the raw upload body (the server checks it against the file name). */
export function uploadMediaType(name: string): string {
  return name.toLowerCase().endsWith(".xlsx") ? XLSX_MEDIA_TYPE : "text/csv";
}
const LONG_DIGITS = /\d{7,}/;

type Batch = {
  batch_id: string;
  file_id?: string;
  status: string;
  validate_only?: boolean;
  source_type?: string;
  operator_code?: string | null;
  effective_from?: string;
  created_at?: string;
  completed_at?: string | null;
  failure_reason?: string | null;
  duplicate_of_batch_id?: string | null;
  counts?: Record<string, number | null>;
};

type SourceVerification = {
  verification_id: string;
  result?: string;
  reason?: string | null;
  expected_sha256?: string | null;
  observed_sha256?: string | null;
  verified_by?: string;
  verified_at?: string;
};

type RowError = { row_number: number | null; field: string | null; code: string; message: string };

type Tower = Record<string, unknown> & { tower_version_id: string };

const STATUS_TEXT: Record<string, string> = {
  awaiting_release:
    "PENDING REVIEW – the file is quarantined; a reviewer other than the uploader must release or reject it.",
  validating: "Validating.",
  validated_only: "Validate-only batch: nothing was imported (it cannot be released).",
  processing: "Processing.",
  completed: "Completed.",
  partially_completed: "Partially completed: some rows were rejected (see row errors).",
  failed: "Failed.",
  rejected_duplicate: "Rejected: duplicate of an earlier batch.",
  rejected_content: "Rejected: the content did not pass the upload checks.",
};

// ---------------------------------------------------------------- column mapping (Step D)
/** Standard tower list columns (contract C-02, PROPOSED) - the keys a mapping may use. */
export const STANDARD_COLUMNS = [
  "generation",
  "mcc",
  "mnc",
  "area_code",
  "cell_identity",
  "cell_id_kind",
  "latitude",
  "longitude",
  "azimuth_deg",
  "site_name",
  "address",
  "district",
  "province",
] as const;
export type ColumnMap = Partial<Record<(typeof STANDARD_COLUMNS)[number], string>>;
const MAX_MAPPED_HEADER = 64;
const MAX_COLUMN_MAP_CHARS = 2000;

/** Fixed explanations of the server's column-mapping codes (upload error or batch failure). */
export const COLUMN_MAP_TEXT: Record<string, string> = {
  invalid_column_map:
    "The column mapping is not valid: use the listed standard columns and file headers of 1–64 printable characters.",
  column_map_conflict:
    "The column mapping is ambiguous: two columns would use the same file header, or a mapped header clashes with another column of the file.",
  missing_required_column:
    "A required column, or a file header named in the column mapping, is missing from the file.",
};

/** Explanation of a fixed column-mapping code, or null (own keys only, never prototype names). */
export function columnMapText(code: string | null | undefined): string | null {
  return code && Object.prototype.hasOwnProperty.call(COLUMN_MAP_TEXT, code) ? COLUMN_MAP_TEXT[code] : null;
}

function hasControlCharacter(value: string): boolean {
  return [...value].some((ch) => {
    const code = ch.codePointAt(0) ?? 0;
    return code < 32 || (code >= 127 && code < 160);
  });
}

/** Trimmed, non-empty entries only; null when nothing is mapped (no parameter is sent). */
export function columnMapParam(map: ColumnMap): string | null {
  const entries = STANDARD_COLUMNS.map((c) => [c, (map[c] ?? "").trim()] as const).filter(([, v]) => v !== "");
  return entries.length ? JSON.stringify(Object.fromEntries(entries)) : null;
}

/** Client-side mapping checks (the server is still the authority). Fixed messages only. */
export function columnMapProblem(map: ColumnMap): string | null {
  const values = STANDARD_COLUMNS.map((c) => (map[c] ?? "").trim()).filter((v) => v !== "");
  if (values.some((v) => v.length > MAX_MAPPED_HEADER)) return "A mapped file header is longer than 64 characters.";
  if (values.some(hasControlCharacter)) return "Mapped file headers cannot contain control characters such as tabs.";
  const folded = values.map((v) => v.toLowerCase());
  if (new Set(folded).size !== folded.length) return "Two columns are mapped to the same file header.";
  if ((columnMapParam(map) ?? "").length > MAX_COLUMN_MAP_CHARS) return "The column mapping is too long.";
  return null;
}

/** Client-side file checks (the server is still the authority). Fixed messages only. */
export function towerFileProblem(file: File | null): string | null {
  if (!file) return "Choose a .csv or .xlsx file.";
  if (!SAFE_FILENAME.test(file.name) || file.name.includes("..")) {
    return "Only .csv or .xlsx files with a simple file name (letters, digits, space, . _ - ( )) can be uploaded.";
  }
  if (LONG_DIGITS.test(file.name)) {
    return "Rename the file: names containing long digit runs are not sent (the file name travels in the URL).";
  }
  if (file.size === 0) return "The file is empty.";
  if (file.size > MAX_CSV_BYTES) return "The file is larger than 20 MB.";
  return null;
}

function Counts({ counts }: { counts?: Record<string, number | null> }) {
  const entries = Object.entries(counts ?? {});
  if (!entries.length) return <span>–</span>;
  return (
    <span className="counts">
      {entries.map(([k, v]) => `${k}: ${text(v)}`).join(" · ")}
    </span>
  );
}

// ---------------------------------------------------------------- upload
function UploadForm({ fetchImpl, onBatch }: { fetchImpl?: FetchLike; onBatch: (b: Batch) => void }) {
  const id = useId();
  const upload = useApiCall<Batch>(fetchImpl, UPLOAD_TIMEOUT_MS);
  const [file, setFile] = useState<File | null>(null);
  const [sourceType, setSourceType] = useState("operator_list");
  const [effectiveFrom, setEffectiveFrom] = useState("");
  const [areaBase, setAreaBase] = useState("dec");
  const [cellBase, setCellBase] = useState("dec");
  const [gnbBits, setGnbBits] = useState("");
  const [operatorCode, setOperatorCode] = useState("");
  const [validateOnly, setValidateOnly] = useState(false);
  const [columnMap, setColumnMap] = useState<ColumnMap>({});
  const [problem, setProblem] = useState<string | null>(null);

  const submit = async () => {
    const fileProblem = towerFileProblem(file);
    const effective = toIsoWithOffset(effectiveFrom);
    let p: string | null = fileProblem;
    if (!p && !effective) p = "Enter the effective-from date and time.";
    if (!p && gnbBits && !(/^\d+$/.test(gnbBits) && +gnbBits >= 22 && +gnbBits <= 32)) {
      p = "gNB id bits must be between 22 and 32.";
    }
    if (!p && operatorCode && !/^[A-Z0-9_-]{1,16}$/.test(operatorCode)) {
      p = "Operator code: up to 16 capital letters, digits, _ or -.";
    }
    if (!p) p = columnMapProblem(columnMap);
    setProblem(p);
    if (p || !file || !effective) return;
    const path =
      `${API}/import` +
      query({
        source_type: sourceType,
        effective_from: effective,
        filename: file.name,
        area_code_base: areaBase,
        cell_identity_base: cellBase,
        gnb_id_bits: gnbBits || undefined,
        operator_code: operatorCode || undefined,
        validate_only: validateOnly ? "true" : undefined,
        column_map: columnMapParam(columnMap),
      });
    const result = await upload.run({ method: "POST-RAW", path, body: file, contentType: uploadMediaType(file.name) });
    if (result.status === "success") onBatch(result.envelope.data);
  };

  return (
    <SafeForm label="Tower CSV upload" onSubmit={submit}>
      <p className="hint">
        CSV or XLSX, up to 20 MB. XLSX: the first worksheet is used and row 1 is the header; codes such as MNC must be
        stored as text and formulas are refused.
      </p>
      <label htmlFor={`${id}-file`}>Tower list file (.csv or .xlsx)</label>
      <input
        id={`${id}-file`}
        type="file"
        accept={`.csv,.xlsx,text/csv,${XLSX_MEDIA_TYPE}`}
        onChange={(e) => setFile(e.target.files?.[0] ?? null)}
      />
      <label htmlFor={`${id}-src`}>Where the list comes from</label>
      <select id={`${id}-src`} value={sourceType} onChange={(e) => setSourceType(e.target.value)}>
        <option value="operator_list">Operator list</option>
        <option value="regulator">Regulator</option>
        <option value="field_survey">Field survey</option>
        <option value="manual">Entered by hand</option>
      </select>
      <label htmlFor={`${id}-eff`}>Effective from</label>
      <input
        id={`${id}-eff`}
        type="datetime-local"
        value={effectiveFrom}
        onChange={(e) => setEffectiveFrom(e.target.value)}
      />
      <label className="inline">
        <input type="checkbox" checked={validateOnly} onChange={(e) => setValidateOnly(e.target.checked)} /> Validate
        only (nothing is imported)
      </label>
      <details className="format-options" data-section="format-options">
        <summary>Number formats and other options</summary>
        <p className="hint">Only change these if the file is not in the usual decimal format.</p>
        <label htmlFor={`${id}-ab`}>Area codes (LAC / TAC) are written in</label>
        <select id={`${id}-ab`} value={areaBase} onChange={(e) => setAreaBase(e.target.value)}>
          <option value="dec">decimal</option>
          <option value="hex">hexadecimal</option>
        </select>
        <label htmlFor={`${id}-cb`}>Cell identities are written in</label>
        <select id={`${id}-cb`} value={cellBase} onChange={(e) => setCellBase(e.target.value)}>
          <option value="dec">decimal</option>
          <option value="hex">hexadecimal</option>
        </select>
        <label htmlFor={`${id}-gnb`}>5G: bits of the cell identity that form the site id (22–32, optional)</label>
        <input id={`${id}-gnb`} type="number" min={22} max={32} value={gnbBits} onChange={(e) => setGnbBits(e.target.value)} />
        <label htmlFor={`${id}-op`}>Operator code (optional)</label>
        <input id={`${id}-op`} type="text" autoComplete="off" value={operatorCode} onChange={(e) => setOperatorCode(e.target.value)} />
      </details>
      <details data-section="column-mapping">
        <summary>Column names (optional)</summary>
        <p className="hint">
          Only if the file's headings differ from the standard column names: enter the file's heading next to the
          standard column and leave the rest empty. Case and surrounding spaces are ignored.
        </p>
        {STANDARD_COLUMNS.map((column) => (
          <span key={column}>
            <label htmlFor={`${id}-map-${column}`}>File header for {column}</label>
            <input
              id={`${id}-map-${column}`}
              type="text"
              autoComplete="off"
              maxLength={MAX_MAPPED_HEADER}
              value={columnMap[column] ?? ""}
              onChange={(e) => setColumnMap({ ...columnMap, [column]: e.target.value })}
            />
          </span>
        ))}
      </details>
      <FormProblem problem={problem} />
      <button type="submit">Upload file</button>
      <CallStatus state={upload.state} label="Uploading…" />
      {upload.state.status === "error" &&
        upload.state.failure.issues
          .filter((issue) => columnMapText(issue) !== null)
          .map((issue) => (
            <p key={issue} role="alert" className="error">
              {columnMapText(issue)}
            </p>
          ))}
      {upload.state.status === "success" && (
        <p role="status" className="success">
          Upload accepted (HTTP {upload.state.httpStatus}): batch status {upload.state.envelope.data.status}.
        </p>
      )}
    </SafeForm>
  );
}

// ---------------------------------------------------------------- batch detail
function BatchDetail({ batchId, fetchImpl, onChanged }: { batchId: string; fetchImpl?: FetchLike; onChanged: () => void }) {
  const id = useId();
  const batch = useApiCall<Batch>(fetchImpl);
  const errors = useApiCall<RowError[]>(fetchImpl);
  // Release runs the import synchronously on the server: same time limit as the upload.
  const review = useApiCall<Batch>(fetchImpl, UPLOAD_TIMEOUT_MS);
  const resume = useApiCall<Batch>(fetchImpl, UPLOAD_TIMEOUT_MS);
  const sourceCheck = useApiCall<SourceVerification>(fetchImpl, UPLOAD_TIMEOUT_MS);
  const sourceHistory = useApiCall<SourceVerification[]>(fetchImpl);
  const [note, setNote] = useState("");
  const [problem, setProblem] = useState<string | null>(null);
  const { run: runBatch } = batch;
  const { run: runErrors } = errors;

  const load = useCallback(() => {
    void runBatch({ method: "GET", path: `${API}/imports/${seg(batchId)}` });
    void runErrors({ method: "GET", path: `${API}/imports/${seg(batchId)}/errors` });
  }, [batchId, runBatch, runErrors]);

  useEffect(load, [load]);

  const decide = async (decision: "release" | "reject") => {
    if (note.trim().length < 3) {
      setProblem("A review note (at least 3 characters) is required.");
      return;
    }
    setProblem(null);
    const result = await review.run({
      method: "POST",
      path: `${API}/imports/${seg(batchId)}/${decision}`,
      body: { note: note.trim() },
    });
    if (result.status === "success") {
      setNote("");
      load();
      onChanged();
    }
  };

  const resumeImport = async () => {
    const result = await resume.run({ method: "POST", path: `${API}/imports/${seg(batchId)}/resume`, body: {} });
    if (result.status === "success") {
      load();
      onChanged();
    }
  };

  const sourcePath = `${API}/imports/${seg(batchId)}/source-verifications`;
  const loadSourceHistory = () => void sourceHistory.run({ method: "GET", path: sourcePath });
  const verifySource = async () => {
    const result = await sourceCheck.run({ method: "POST", path: sourcePath, body: {} });
    if (result.status === "success") loadSourceHistory();
  };
  const checked = sourceCheck.state.status === "success" ? sourceCheck.state.envelope.data : null;
  const checks = sourceHistory.state.status === "success" ? asArray<SourceVerification>(sourceHistory.state.envelope.data) : null;

  const data = batch.state.status === "success" ? batch.state.envelope.data : null;
  const rows = errors.state.status === "success" ? asArray<RowError>(errors.state.envelope.data) : null;

  return (
    <section className="panel" aria-label="Import batch">
      <h4>Batch {batchId}</h4>
      <CallStatus state={batch.state} />
      {data && (
        <dl className="facts">
          <dt>Status</dt>
          <dd data-batch-status={data.status}>
            {data.status} – {STATUS_TEXT[data.status] ?? "Unknown status."}
          </dd>
          <dt>Failure reason</dt>
          <dd>
            {text(data.failure_reason)}
            {columnMapText(data.failure_reason) ? ` – ${columnMapText(data.failure_reason)}` : ""}
          </dd>
          <dt>Duplicate of</dt>
          <dd>{text(data.duplicate_of_batch_id)}</dd>
          <dt>Counts</dt>
          <dd>
            <Counts counts={data.counts} />
          </dd>
        </dl>
      )}
      <h5>Row errors</h5>
      <CallStatus state={errors.state} />
      {rows && rows.length === 0 && <EmptyState>No row errors recorded for this batch.</EmptyState>}
      {rows && rows.length > 0 && (
        <table className="data-table">
          <thead>
            <tr>
              <th>Row</th>
              <th>Field</th>
              <th>Code</th>
              <th>Message</th>
            </tr>
          </thead>
          <tbody>
            {rows.map((r, i) => (
              <tr key={i}>
                <td>{text(r.row_number)}</td>
                <td>{text(r.field)}</td>
                <td>
                  <code>{text(r.code)}</code>
                </td>
                <td>{text(r.message)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
      {data?.status === "awaiting_release" && (
        <SafeForm label="Review decision" onSubmit={() => void decide("release")}>
          <p className="hint">Two-person rule: the reviewer must not be the uploader (the server decides).</p>
          <label htmlFor={`${id}-note`}>Review note (required)</label>
          <textarea id={`${id}-note`} value={note} maxLength={1000} onChange={(e) => setNote(e.target.value)} />
          <FormProblem problem={problem} />
          <button type="submit">Release</button>
          <button type="button" onClick={() => void decide("reject")}>
            Reject
          </button>
          <CallStatus state={review.state} label="Submitting decision…" />
        </SafeForm>
      )}
      {data?.status === "awaiting_release" && data.validate_only !== true && (
        <div className="resume" data-section="resume">
          <p className="hint">
            Resume import: only for a batch whose file has already been released by a reviewer (for example an
            interrupted import). The server refuses it otherwise (conflict).
          </p>
          <button type="button" onClick={() => void resumeImport()}>
            Resume import
          </button>
          <CallStatus state={resume.state} label="Resuming import…" />
          {resume.state.status === "success" && (
            <p role="status" className="success">
              Import resumed: batch status {resume.state.envelope.data.status}.
            </p>
          )}
        </div>
      )}
      <div className="source-verification" data-section="source-verification">
        <h5>Source file integrity</h5>
        <p className="hint">
          Re-reads the stored source file and compares its SHA-256. Must be done by an authorised user other than the
          uploader (the server decides); every check is recorded.
        </p>
        <button type="button" onClick={() => void verifySource()} disabled={sourceCheck.state.status === "loading"}>
          Verify source file
        </button>{" "}
        <button type="button" onClick={loadSourceHistory}>
          Verification history
        </button>
        <CallStatus state={sourceCheck.state} label="Verifying…" />
        {checked && (
          <p role="status" className={checked.result === "pass" ? "success" : "warn"} data-source-result={checked.result}>
            Result: {text(checked.result)}
            {checked.reason ? ` (${checked.reason})` : ""} · expected <code className="hash">{text(checked.expected_sha256)}</code> ·
            observed <code className="hash">{text(checked.observed_sha256)}</code>
          </p>
        )}
        <CallStatus state={sourceHistory.state} label="Loading history…" />
        {checks && checks.length === 0 && <EmptyState>No source file verifications recorded.</EmptyState>}
        {checks && checks.length > 0 && (
          <table className="data-table compact">
            <thead>
              <tr>
                <th>Verified</th>
                <th>By</th>
                <th>Result</th>
                <th>Reason</th>
              </tr>
            </thead>
            <tbody>
              {checks.map((c) => (
                <tr key={c.verification_id}>
                  <td>{text(c.verified_at)}</td>
                  <td>{text(c.verified_by)}</td>
                  <td>{text(c.result)}</td>
                  <td>{text(c.reason)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </div>
    </section>
  );
}

// ---------------------------------------------------------------- batch list
function ImportPanel({ fetchImpl }: { fetchImpl?: FetchLike }) {
  const list = useApiCall<Batch[]>(fetchImpl);
  const [cursor, setCursor] = useState<string | null>(null);
  const [selected, setSelected] = useState<string | null>(null);
  const [allBatches, setAllBatches] = useState(false);
  const { run } = list;

  const load = useCallback(
    (c: string | null) => {
      setCursor(c);
      void run({ method: "GET", path: `${API}/imports` + query({ limit: 20, cursor: c }) });
    },
    [run],
  );

  useEffect(() => load(null), [load]);

  const items = list.state.status === "success" ? asArray<Batch>(list.state.envelope.data) : null;
  const next = list.state.status === "success" ? list.state.envelope.page?.next_cursor ?? null : null;

  return (
    <section className="panel" aria-labelledby="tower-import-h">
      <h3 id="tower-import-h">Import a tower list</h3>
      <UploadForm
        fetchImpl={fetchImpl}
        onBatch={(b) => {
          if (isUuid(b.batch_id)) setSelected(b.batch_id);
          load(null);
        }}
      />
      <h4>Earlier imports</h4>
      <CallStatus state={list.state} />
      {items && items.length === 0 && <EmptyState>No import batches.</EmptyState>}
      {items && items.length > 0 && (
        <table className="data-table">
          <thead>
            <tr>
              <th>When</th>
              <th>Status</th>
              <th>Source</th>
              <th>Result</th>
              <th />
            </tr>
          </thead>
          <tbody>
            {(allBatches ? items : items.slice(0, SHOWN_BATCHES)).map((b) => (
              <tr key={b.batch_id}>
                <td>{shortWhen(b.created_at)}</td>
                <td>{batchStatusText(b.status, b.validate_only)}</td>
                <td>{text(b.source_type).replace(/_/g, " ")}</td>
                <td>{batchCountsText(b.counts)}</td>
                <td>
                  {isUuid(b.batch_id) && (
                    <button type="button" onClick={() => setSelected(b.batch_id)}>
                      Open batch
                    </button>
                  )}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
      <div className="pager">
        {items && items.length > SHOWN_BATCHES && !allBatches && (
          <button type="button" onClick={() => setAllBatches(true)}>
            Show all {items.length} imports
          </button>
        )}
        {cursor && (
          <button type="button" onClick={() => load(null)}>
            First page
          </button>
        )}
        {next && (
          <button type="button" onClick={() => load(next)}>
            Next batches
          </button>
        )}
      </div>
      {selected && <BatchDetail key={selected} batchId={selected} fetchImpl={fetchImpl} onChanged={() => load(cursor)} />}
    </section>
  );
}

// ---------------------------------------------------------------- tower details
/** GET /towers/history?logical_key= (D3-01 Step B): every version of one logical tower. */
export function towerHistoryPath(logicalKey: string): string {
  return `${API}/history${query({ logical_key: logicalKey })}`;
}

function TowerDetails({ towerId, logicalKey, fetchImpl }: { towerId: string; logicalKey?: string; fetchImpl?: FetchLike }) {
  const id = useId();
  const tower = useApiCall<Tower>(fetchImpl);
  const history = useApiCall<Tower[]>(fetchImpl);
  const log = useApiCall<Array<Record<string, unknown>>>(fetchImpl);
  const verify = useApiCall<Tower>(fetchImpl);
  const [status, setStatus] = useState("verified");
  const [note, setNote] = useState("");
  const [evidenceRef, setEvidenceRef] = useState("");
  const [problem, setProblem] = useState<string | null>(null);
  // Version whose append-only verification log is shown (verifications are per version).
  const [logVersion, setLogVersion] = useState(towerId);
  const [reloads, setReloads] = useState(0);
  const { run: runTower } = tower;
  const { run: runHistory } = history;
  const { run: runLog } = log;
  const base = `${API}/${seg(towerId)}`;

  const t = tower.state.status === "success" ? asRecord(tower.state.envelope.data) : null;
  // The history is looked up by the LOGICAL key: the selected register row's key, otherwise (map
  // selection) the key of the loaded version. Only a loaded version without a usable key falls
  // back to the per-version history route.
  const loadedKey = t && typeof t.logical_key === "string" && t.logical_key ? t.logical_key : null;
  const historyKey = logicalKey || loadedKey;
  const historyPath = historyKey ? towerHistoryPath(historyKey) : t ? `${base}/history` : null;

  useEffect(() => {
    void runTower({ method: "GET", path: base });
  }, [base, runTower, reloads]);
  useEffect(() => {
    if (historyPath) void runHistory({ method: "GET", path: historyPath });
  }, [historyPath, runHistory, reloads]);
  useEffect(() => {
    void runLog({ method: "GET", path: `${API}/${seg(logVersion)}/verifications` });
  }, [logVersion, runLog, reloads]);

  const load = () => {
    setLogVersion(towerId);
    setReloads((n) => n + 1);
  };

  const submit = async () => {
    let p: string | null = null;
    if (note.trim().length < 3) p = "A verification note (at least 3 characters) is required.";
    else if (evidenceRef && !isRef(evidenceRef)) p = "Evidence reference: letters, digits, . _ : - only (max 128).";
    setProblem(p);
    if (p) return;
    const result = await verify.run({
      method: "POST",
      path: `${API}/${seg(towerId)}/verifications`,
      body: { status, note: note.trim(), ...(evidenceRef ? { evidence_reference: evidenceRef } : {}) },
    });
    if (result.status === "success") {
      setNote("");
      load();
    }
  };

  const versions = history.state.status === "success" ? asArray<Tower>(history.state.envelope.data) : null;
  const logVersionRow = versions?.find((v) => v.tower_version_id === logVersion);
  const entries = log.state.status === "success" ? asArray<Record<string, unknown>>(log.state.envelope.data) : null;
  const FIELDS = [
    "tower_version_id",
    "logical_key",
    "network_generation",
    "mcc",
    "mnc",
    "operator_code",
    "area_code_type",
    "area_code",
    "cell_id_kind",
    "cell_identity",
    "site_id",
    "local_cell_id",
    "coordinates_status",
    "site_name",
    "address",
    "district",
    "province",
    "azimuth_deg",
    "source_type",
    "batch_id",
    "source_row_number",
    "verification_status",
    "verified_by",
    "verified_at",
    "valid_from",
    "valid_to",
    "change_type",
  ];

  return (
    <section className="panel" aria-label="Tower details">
      <h4>Tower version details</h4>
      <CallStatus state={tower.state} />
      {t && (
        <>
          <ServerNotices meta={tower.state.status === "success" ? tower.state.envelope.meta : undefined} />
          <dl className="facts">
            {FIELDS.map((f) => (
              <div key={f} className="fact">
                <dt>{f}</dt>
                <dd>{text(t[f])}</dd>
              </div>
            ))}
            <div className="fact">
              <dt>coordinates</dt>
              <dd>{coords(t.latitude, t.longitude)}</dd>
            </div>
          </dl>
        </>
      )}
      <h5>Version history (oldest first)</h5>
      {historyKey && (
        <p className="hint" data-history="logical-key">
          All versions of logical tower <code>{historyKey}</code>.
        </p>
      )}
      <CallStatus state={history.state} label="Loading history…" />
      {versions && versions.length === 0 && <EmptyState>No versions returned.</EmptyState>}
      {versions && versions.length > 0 && (
        <table className="data-table" aria-label="Versions of the logical tower">
          <thead>
            <tr>
              <th>Valid from</th>
              <th>Valid to</th>
              <th>Change</th>
              <th>Verification</th>
              <th>Coordinates</th>
              <th />
            </tr>
          </thead>
          <tbody>
            {versions.map((v) => (
              <tr key={String(v.tower_version_id)} aria-current={v.tower_version_id === towerId ? "true" : undefined}>
                <td>
                  {text(v.valid_from)}
                  {v.tower_version_id === towerId && " (selected version)"}
                </td>
                <td>{text(v.valid_to)}</td>
                <td>{text(v.change_type)}</td>
                <td>{text(v.verification_status)}</td>
                <td>{coords(v.latitude, v.longitude)}</td>
                <td>
                  {isUuid(v.tower_version_id) && (
                    <button
                      type="button"
                      aria-pressed={v.tower_version_id === logVersion}
                      onClick={() => setLogVersion(v.tower_version_id)}
                    >
                      Verifications
                    </button>
                  )}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
      <h5>Verification history (append-only)</h5>
      <p className="hint" data-log-version={logVersion}>
        {logVersion === towerId
          ? "Verification changes of the selected version."
          : `Verification changes of the version valid from ${text(logVersionRow?.valid_from)}.`}
      </p>
      <CallStatus state={log.state} />
      {entries && entries.length === 0 && <EmptyState>No verification changes recorded.</EmptyState>}
      {entries && entries.length > 0 && (
        <table className="data-table">
          <thead>
            <tr>
              <th>Recorded</th>
              <th>Old</th>
              <th>New</th>
              <th>Actor</th>
              <th>Note</th>
            </tr>
          </thead>
          <tbody>
            {entries.map((e, i) => (
              <tr key={i}>
                <td>{text(e.recorded_at)}</td>
                <td>{text(e.old_status)}</td>
                <td>{text(e.new_status)}</td>
                <td>{text(e.actor)}</td>
                <td>{text(e.note)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
      <SafeForm label="Change verification status" onSubmit={() => void submit()}>
        <label htmlFor={`${id}-st`}>New status</label>
        <select id={`${id}-st`} value={status} onChange={(e) => setStatus(e.target.value)}>
          <option value="unverified">unverified</option>
          <option value="verified">verified</option>
          <option value="disputed">disputed</option>
          <option value="retired">retired</option>
        </select>
        <label htmlFor={`${id}-vn`}>Verification note (required)</label>
        <textarea id={`${id}-vn`} value={note} maxLength={1000} onChange={(e) => setNote(e.target.value)} />
        <label htmlFor={`${id}-er`}>Evidence reference (optional)</label>
        <input id={`${id}-er`} type="text" autoComplete="off" maxLength={128} value={evidenceRef} onChange={(e) => setEvidenceRef(e.target.value)} />
        <FormProblem problem={problem} />
        <button type="submit">Record verification</button>
        <CallStatus state={verify.state} label="Recording…" />
        {verify.state.status === "success" && <p role="status" className="success">Verification recorded.</p>}
      </SafeForm>
    </section>
  );
}

// ---------------------------------------------------------------- register
type Filters = {
  generation: string;
  mcc: string;
  mnc: string;
  area_code: string;
  cell_identity: string;
  operator_code: string;
  district: string;
  verification_status: string;
  site_id: string;
  site_name: string;
  min_lat: string;
  min_lon: string;
  max_lat: string;
  max_lon: string;
  as_of: string;
  near_lat: string;
  near_lon: string;
  radius_km: string;
};
export const NO_FILTERS: Filters = {
  generation: "",
  mcc: "",
  mnc: "",
  area_code: "",
  cell_identity: "",
  operator_code: "",
  district: "",
  verification_status: "",
  site_id: "",
  site_name: "",
  min_lat: "",
  min_lon: "",
  max_lat: "",
  max_lon: "",
  as_of: "",
  near_lat: "",
  near_lon: "",
  radius_km: "",
};
// Limits of the GET /towers query parameters (docs/D3_PHASE1_API.md, D3-01).
const MAX_AREA_CODE = 16_777_215;
const MAX_CELL_IDENTITY = 68_719_476_735;
const MAX_NEAR_RADIUS_KM = 100;
const MAX_SITE_ID = 4_294_967_295;
const MAX_SITE_NAME = 128;

function intIn(value: string, max: number): boolean {
  return /^\d{1,11}$/.test(value) && Number(value) <= max;
}

function numIn(value: string, min: number, max: number): boolean {
  const n = Number(value);
  return value.trim() !== "" && Number.isFinite(n) && n >= min && n <= max;
}

/** Plain decimal degrees only (no exponent, hex or "Infinity"), within [min, max]. */
function degreesIn(value: string, min: number, max: number): boolean {
  return /^-?\d{1,3}(\.\d{1,9})?$/.test(value.trim()) && numIn(value, min, max);
}

function bboxProblem(f: Filters): string | null {
  const box = [f.min_lat, f.min_lon, f.max_lat, f.max_lon];
  if (box.every((v) => v.trim() === "")) return null;
  if (!box.every((v) => v.trim() !== "")) {
    return "The bounding box needs minimum and maximum latitude and longitude together.";
  }
  if (!degreesIn(f.min_lat, -90, 90) || !degreesIn(f.max_lat, -90, 90)) {
    return "Bounding-box latitudes must be decimal degrees from -90 to 90.";
  }
  if (!degreesIn(f.min_lon, -180, 180) || !degreesIn(f.max_lon, -180, 180)) {
    return "Bounding-box longitudes must be decimal degrees from -180 to 180.";
  }
  if (Number(f.min_lat) >= Number(f.max_lat) || Number(f.min_lon) >= Number(f.max_lon)) {
    return "Bounding-box minimums must be below the maximums.";
  }
  return null;
}

export function filterProblem(f: Filters): string | null {
  if (f.mcc && !/^\d{3}$/.test(f.mcc)) return "MCC must be 3 digits.";
  if (f.mnc && !/^\d{2,3}$/.test(f.mnc)) return "MNC must be 2 or 3 digits.";
  if (f.area_code && !intIn(f.area_code, MAX_AREA_CODE)) return "Area code must be a whole number up to 16777215.";
  if (f.cell_identity && !intIn(f.cell_identity, MAX_CELL_IDENTITY)) {
    return "Cell identity must be a whole number up to 68719476735.";
  }
  if (f.operator_code && !/^[A-Z0-9_-]{1,16}$/.test(f.operator_code)) {
    return "Operator code: up to 16 capital letters, digits, _ or -.";
  }
  if (f.district.length > 64) return "District is too long.";
  if (f.site_id.trim() && !(/^\d{1,10}$/.test(f.site_id.trim()) && Number(f.site_id) <= MAX_SITE_ID)) {
    return "Site ID must be a whole number from 0 to 4294967295.";
  }
  if (f.site_name.trim().length > MAX_SITE_NAME) return "Site name is too long (at most 128 characters).";
  if (f.as_of && !toIsoWithOffset(f.as_of)) return "Enter a valid as-of date and time.";
  const box = bboxProblem(f);
  if (box) return box;
  const near = [f.near_lat, f.near_lon, f.radius_km];
  if (near.some((v) => v.trim() !== "")) {
    if (!near.every((v) => v.trim() !== "")) return "Near search needs latitude, longitude and radius together.";
    if (!numIn(f.near_lat, -90, 90) || !numIn(f.near_lon, -180, 180)) return "Enter a valid near latitude and longitude.";
    if (!numIn(f.radius_km, 0, MAX_NEAR_RADIUS_KM) || Number(f.radius_km) <= 0) {
      return "The near radius must be greater than 0 and at most 100 km.";
    }
    if (f.min_lat.trim() !== "") return "Use either the bounding box or the near search, not both.";
  }
  return null;
}

/** Points for the map: tower versions of the current page that have coordinates. */
/** Logical key of the selected version, if it is on the current register page (server value). */
export function logicalKeyOf(items: Tower[] | null, towerVersionId: string): string | undefined {
  const key = items?.find((t) => t.tower_version_id === towerVersionId)?.logical_key;
  return typeof key === "string" && key ? key : undefined;
}

export function towerPoints(items: Tower[]): MapPoint[] {
  return items
    .filter((t) => typeof t.latitude === "number" && typeof t.longitude === "number" && isUuid(t.tower_version_id))
    .map((t) => ({ id: t.tower_version_id, latitude: t.latitude as number, longitude: t.longitude as number }));
}

function RegisterPanel({ fetchImpl }: { fetchImpl?: FetchLike }) {
  const id = useId();
  const list = useApiCall<Tower[]>(fetchImpl);
  const [draft, setDraft] = useState<Filters>(NO_FILTERS);
  const [applied, setApplied] = useState<Filters>(NO_FILTERS);
  const [cursor, setCursor] = useState<string | null>(null);
  const [selected, setSelected] = useState<string | null>(null);
  const [problem, setProblem] = useState<string | null>(null);
  const [showMap, setShowMap] = useState(false);
  const { run } = list;

  const load = useCallback(
    (filters: Filters, c: string | null) => {
      setApplied(filters);
      setCursor(c);
      void run({
        method: "GET",
        path:
          API +
          query({
            generation: filters.generation,
            mcc: filters.mcc,
            mnc: filters.mnc,
            area_code: filters.area_code,
            cell_identity: filters.cell_identity,
            operator_code: filters.operator_code,
            district: filters.district.trim(),
            verification_status: filters.verification_status,
            site_id: filters.site_id.trim() || undefined,
            site_name: filters.site_name.trim() || undefined,
            min_lat: filters.min_lat.trim() || undefined,
            min_lon: filters.min_lon.trim() || undefined,
            max_lat: filters.max_lat.trim() || undefined,
            max_lon: filters.max_lon.trim() || undefined,
            as_of: filters.as_of ? toIsoWithOffset(filters.as_of) : undefined,
            near_lat: filters.near_lat.trim() || undefined,
            near_lon: filters.near_lon.trim() || undefined,
            radius_m: filters.radius_km.trim() ? Math.round(Number(filters.radius_km) * 1000) : undefined,
            limit: 50,
            cursor: c,
          }),
      });
    },
    [run],
  );

  useEffect(() => load(NO_FILTERS, null), [load]);

  const items = list.state.status === "success" ? asArray<Tower>(list.state.envelope.data) : null;
  const next = list.state.status === "success" ? list.state.envelope.page?.next_cursor ?? null : null;
  const set = (patch: Partial<Filters>) => setDraft({ ...draft, ...patch });

  return (
    <section className="panel" aria-labelledby="tower-register-h">
      <h3 id="tower-register-h">Tower list</h3>
      <SafeForm
        label="Tower register filters"
        onSubmit={() => {
          const p = filterProblem(draft);
          setProblem(p);
          if (!p) load(draft, null);
        }}
      >
        <div className="tower-filters">
          <div className="tower-filter">
            <label htmlFor={`${id}-sname`}>Site name (exact, any case)</label>
            <input id={`${id}-sname`} type="text" autoComplete="off" maxLength={MAX_SITE_NAME} value={draft.site_name} onChange={(e) => set({ site_name: e.target.value })} />
          </div>
          <div className="tower-filter">
            <label htmlFor={`${id}-d`}>District</label>
            <input id={`${id}-d`} type="text" maxLength={64} value={draft.district} onChange={(e) => set({ district: e.target.value })} />
          </div>
          <div className="tower-filter">
            <label htmlFor={`${id}-g`}>Generation</label>
            <select id={`${id}-g`} value={draft.generation} onChange={(e) => set({ generation: e.target.value })}>
              <option value="">any</option>
              {["2G", "3G", "4G", "5G"].map((g) => (
                <option key={g} value={g}>
                  {g}
                </option>
              ))}
            </select>
          </div>
          <div className="tower-filter">
            <label htmlFor={`${id}-vs`}>Verification status</label>
            <select id={`${id}-vs`} value={draft.verification_status} onChange={(e) => set({ verification_status: e.target.value })}>
              <option value="">any</option>
              {["unverified", "verified", "disputed", "retired"].map((s) => (
                <option key={s} value={s}>
                  {s}
                </option>
              ))}
            </select>
          </div>
        </div>
        <details className="more-filters" data-section="more-filters">
          <summary>More filters (network codes, site id, date)</summary>
          <div className="tower-filters">
            <div className="tower-filter">
              <label htmlFor={`${id}-mcc`}>MCC</label>
              <input id={`${id}-mcc`} type="text" maxLength={3} value={draft.mcc} onChange={(e) => set({ mcc: e.target.value })} />
            </div>
            <div className="tower-filter">
              <label htmlFor={`${id}-mnc`}>MNC</label>
              <input id={`${id}-mnc`} type="text" maxLength={3} value={draft.mnc} onChange={(e) => set({ mnc: e.target.value })} />
            </div>
            <div className="tower-filter">
              <label htmlFor={`${id}-ac`}>Area code (LAC/TAC, decimal)</label>
              <input id={`${id}-ac`} type="text" inputMode="numeric" maxLength={8} value={draft.area_code} onChange={(e) => set({ area_code: e.target.value })} />
            </div>
            <div className="tower-filter">
              <label htmlFor={`${id}-ci`}>Cell identity (decimal)</label>
              <input id={`${id}-ci`} type="text" inputMode="numeric" maxLength={11} value={draft.cell_identity} onChange={(e) => set({ cell_identity: e.target.value })} />
            </div>
            <div className="tower-filter">
              <label htmlFor={`${id}-opc`}>Operator code</label>
              <input id={`${id}-opc`} type="text" autoComplete="off" maxLength={16} value={draft.operator_code} onChange={(e) => set({ operator_code: e.target.value })} />
            </div>
            <div className="tower-filter">
              <label htmlFor={`${id}-sid`}>Site ID (eNB / gNB / RNC, decimal)</label>
              <input id={`${id}-sid`} type="text" inputMode="numeric" maxLength={10} value={draft.site_id} onChange={(e) => set({ site_id: e.target.value })} />
            </div>
            <div className="tower-filter">
              <label htmlFor={`${id}-asof`}>As of (default: current versions)</label>
              <input id={`${id}-asof`} type="datetime-local" value={draft.as_of} onChange={(e) => set({ as_of: e.target.value })} />
            </div>
          </div>
        </details>
        <details className="more-filters" data-section="area-filters">
          <summary>Search by position (near a point, or inside a box)</summary>
          <div className="filter-pair">
            <fieldset>
              <legend>Near a point (all three together)</legend>
              <label htmlFor={`${id}-nlat`}>Near latitude</label>
              <input id={`${id}-nlat`} type="text" inputMode="decimal" value={draft.near_lat} onChange={(e) => set({ near_lat: e.target.value })} />
              <label htmlFor={`${id}-nlon`}>Near longitude</label>
              <input id={`${id}-nlon`} type="text" inputMode="decimal" value={draft.near_lon} onChange={(e) => set({ near_lon: e.target.value })} />
              <label htmlFor={`${id}-nr`}>Radius (km, max 100)</label>
              <input id={`${id}-nr`} type="text" inputMode="decimal" value={draft.radius_km} onChange={(e) => set({ radius_km: e.target.value })} />
            </fieldset>
            <fieldset>
              <legend>Inside a box (all four together; not with the near search)</legend>
              <label htmlFor={`${id}-bminlat`}>Minimum latitude</label>
              <input id={`${id}-bminlat`} type="text" inputMode="decimal" value={draft.min_lat} onChange={(e) => set({ min_lat: e.target.value })} />
              <label htmlFor={`${id}-bminlon`}>Minimum longitude</label>
              <input id={`${id}-bminlon`} type="text" inputMode="decimal" value={draft.min_lon} onChange={(e) => set({ min_lon: e.target.value })} />
              <label htmlFor={`${id}-bmaxlat`}>Maximum latitude</label>
              <input id={`${id}-bmaxlat`} type="text" inputMode="decimal" value={draft.max_lat} onChange={(e) => set({ max_lat: e.target.value })} />
              <label htmlFor={`${id}-bmaxlon`}>Maximum longitude</label>
              <input id={`${id}-bmaxlon`} type="text" inputMode="decimal" value={draft.max_lon} onChange={(e) => set({ max_lon: e.target.value })} />
            </fieldset>
          </div>
        </details>
        <FormProblem problem={problem} />
        <button type="submit">Search towers</button>
      </SafeForm>
      <CallStatus state={list.state} />
      {list.state.status === "success" && (
        <>
          <ServingTowerNotice />
          <ServerNotices meta={{ disclaimer: list.state.envelope.meta?.disclaimer }} />
        </>
      )}
      {items && items.length === 0 && <EmptyState>No tower versions match these filters.</EmptyState>}
      {items && items.length > 0 && (
        <table className="data-table">
          <thead>
            <tr>
              <th>Logical key</th>
              <th>Gen</th>
              <th>Site</th>
              <th>District</th>
              <th>Coordinates</th>
              <th>Verification</th>
              <th>Valid from</th>
              {items.some((x) => x.valid_to) && <th>Valid to</th>}
              <th />
            </tr>
          </thead>
          <tbody>
            {items.map((t) => (
              <tr key={t.tower_version_id}>
                <td>{text(t.logical_key)}</td>
                <td>{text(t.network_generation)}</td>
                <td>{text(t.site_name)}</td>
                <td>{text(t.district)}</td>
                <td>{coords(t.latitude, t.longitude)}</td>
                <td>{text(t.verification_status)}</td>
                <td>{shortWhen(t.valid_from)}</td>
                {items.some((x) => x.valid_to) && <td>{shortWhen(t.valid_to)}</td>}
                <td>
                  {isUuid(t.tower_version_id) && (
                    <button type="button" onClick={() => setSelected(t.tower_version_id)}>
                      Tower details
                    </button>
                  )}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
      <div className="pager">
        {cursor && (
          <button type="button" onClick={() => load(applied, null)}>
            First page
          </button>
        )}
        {next && (
          <button type="button" onClick={() => load(applied, next)}>
            Next towers
          </button>
        )}
        {items && items.length > 0 && (
          <button type="button" onClick={() => setShowMap(!showMap)} aria-expanded={showMap}>
            {showMap ? "Hide map" : "Show towers on map"}
          </button>
        )}
      </div>
      {showMap && items && (
        <section className="panel" aria-label="Tower map" data-section="tower-map">
          <p className="hint">
            Tower versions of this page with coordinates ({towerPoints(items).length} of {items.length}); click a point for
            details.
          </p>
          <LazyMapShell basemap={osmByDefault() ? "osm" : "default"} points={towerPoints(items)} onSelect={setSelected} fit />
        </section>
      )}
      {selected && (
        <TowerDetails key={selected} towerId={selected} logicalKey={logicalKeyOf(items, selected)} fetchImpl={fetchImpl} />
      )}
    </section>
  );
}

export function TowersScreen({ fetchImpl }: { fetchImpl?: FetchLike }) {
  const [tab, setTab] = useState<"list" | "import">("list");
  return (
    <section className="screen" aria-labelledby="towers-h">
      <h2 id="towers-h">Tower master data</h2>
      <p className="hint">Tower reference data used to place records on the map. It is not part of any case.</p>
      <div className="tabs" role="tablist" aria-label="Tower master data">
        {([["list", "Tower list"], ["import", "Import towers"]] as const).map(([id, title]) => (
          <button key={id} type="button" role="tab" aria-selected={tab === id} className={tab === id ? "tab active" : "tab"} onClick={() => setTab(id)}>
            {title}
          </button>
        ))}
      </div>
      {/* Both panels stay mounted so nothing typed or loaded is lost when switching; the stylesheet hides the inactive one. */}
      <div className={tab === "list" ? "tab-panel" : "tab-panel is-inactive"} role="tabpanel" aria-label="Tower list">
        <RegisterPanel fetchImpl={fetchImpl} />
      </div>
      <div className={tab === "import" ? "tab-panel" : "tab-panel is-inactive"} role="tabpanel" aria-label="Import towers">
        <ImportPanel fetchImpl={fetchImpl} />
      </div>
    </section>
  );
}
