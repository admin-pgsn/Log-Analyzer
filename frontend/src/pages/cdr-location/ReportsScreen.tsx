/**
 * D3-10 Reports: POST /cases/{case}/reports (201), GET /cases/{case}/reports,
 * GET …/reports/{id}/content (in-app download: fetched by the client so that 401 / 403 / 404
 * are shown as fixed messages instead of a raw error body), POST …/reports/{id}/export
 * ({format, justification}; binary response). Reports are NOT certified (DR-15).
 */
import { useCallback, useEffect, useId, useState } from "react";

import type { FetchLike } from "../../api/cdr-location/client";
import { callBlob, casePrefix, seg, type ApiFailure } from "../../api/cdr-location/request";
import { useApiCall } from "../../api/cdr-location/useApiCall";
import { CallStatus, EmptyState, FailureMessage, FormProblem } from "../../components/cdr-location/ApiStatus";
import { useActiveNumbers } from "../../components/cdr-location/activeNumbers";
import { asArray, fileSize, isUuid, shortWhen, text } from "../../components/cdr-location/format";
import { EntityFields, PeriodFields, SafeForm, entityBody, entityProblem, newEntity, periodBody, recentPeriod, type EntityDraft, type PeriodDraft } from "../../components/cdr-location/forms";
import { ServerNotices } from "../../components/cdr-location/Notices";
import { reportTarget } from "../../components/cdr-location/integrity";
import { IntegrityCell } from "./EvidenceScreen";
import { ScreenFrame } from "./common";

const REPORT_TIMEOUT_MS = 60_000;

type Report = {
  report_id: string;
  case_id?: string;
  format?: string;
  status?: string;
  created_by?: string;
  created_at?: string;
  content_sha256?: string | null;
  size_bytes?: number | null;
  certified?: boolean;
  disclaimer?: string;
};

export function NotCertifiedNotice() {
  return (
    <p className="notice notice-warning" data-notice="not-certified">
      NOT CERTIFIED: these are development reports, not official or certified forensic reports (no approval or signature
      process exists). Indicators in them need analyst review; they are not proof.
    </p>
  );
}

export function reportContentPath(caseId: string, reportId: string): string {
  return `${casePrefix(caseId)}/reports/${seg(reportId)}/content`;
}

/** Saves a Blob through a temporary same-origin object URL; false if the browser cannot. */
function saveBlob(blob: Blob, name: string): boolean {
  if (typeof URL.createObjectURL !== "function") return false;
  const url = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = url;
  link.download = name;
  document.body.appendChild(link);
  link.click();
  link.remove();
  setTimeout(() => URL.revokeObjectURL(url), 0);
  return true;
}

type ExportState = { status: "idle" | "loading" | "saved" | "not-saved" } | { status: "error"; failure: ApiFailure };

/** N6: verified download through the API client (custody `evidence.accessed` on the server). */
function DownloadButton({ caseId, report, fetchImpl }: { caseId: string; report: Report; fetchImpl?: FetchLike }) {
  const [state, setState] = useState<ExportState>({ status: "idle" });
  const download = async () => {
    setState({ status: "loading" });
    const result = await callBlob({ method: "GET", path: reportContentPath(caseId, report.report_id) }, fetchImpl, REPORT_TIMEOUT_MS);
    if (!result.ok) {
      setState({ status: "error", failure: result.failure });
      return;
    }
    const extension = report.format === "xlsx" ? "xlsx" : "pdf";
    setState({ status: saveBlob(result.blob, result.filename ?? `${report.report_id}.${extension}`) ? "saved" : "not-saved" });
  };
  return (
    <span className="download" data-download={state.status}>
      <button type="button" onClick={() => void download()} disabled={state.status === "loading"}>
        Download
      </button>
      {state.status === "loading" && (
        <span role="status" className="loading">
          {" "}
          Downloading…
        </span>
      )}
      {state.status === "saved" && (
        <span role="status" className="success">
          {" "}
          Downloaded.
        </span>
      )}
      {state.status === "not-saved" && <span role="status"> This browser cannot save the file.</span>}
      {state.status === "error" && <FailureMessage failure={state.failure} />}
    </span>
  );
}

function ExportForm({ caseId, report, fetchImpl }: { caseId: string; report: Report; fetchImpl?: FetchLike }) {
  const id = useId();
  const [format, setFormat] = useState(report.format === "xlsx" ? "xlsx" : "pdf");
  const [justification, setJustification] = useState("");
  const [problem, setProblem] = useState<string | null>(null);
  const [state, setState] = useState<ExportState>({ status: "idle" });

  const submit = async () => {
    if (justification.trim().length < 3) {
      setProblem("A justification (at least 3 characters) is required for an export.");
      return;
    }
    setProblem(null);
    setState({ status: "loading" });
    const result = await callBlob(
      {
        method: "POST",
        path: `${casePrefix(caseId)}/reports/${seg(report.report_id)}/export`,
        body: { format, justification: justification.trim() },
      },
      fetchImpl,
      REPORT_TIMEOUT_MS,
    );
    if (!result.ok) {
      setState({ status: "error", failure: result.failure });
      return;
    }
    setState({ status: saveBlob(result.blob, result.filename ?? `${report.report_id}.${format}`) ? "saved" : "not-saved" });
  };

  return (
    <SafeForm label={`Export report ${report.report_id}`} onSubmit={() => void submit()}>
      <label htmlFor={`${id}-f`}>Export format</label>
      <select id={`${id}-f`} value={format} onChange={(e) => setFormat(e.target.value)}>
        <option value="pdf">PDF</option>
        <option value="xlsx">Excel</option>
      </select>
      <label htmlFor={`${id}-j`}>Export justification (required)</label>
      <textarea id={`${id}-j`} maxLength={1000} value={justification} onChange={(e) => setJustification(e.target.value)} />
      <FormProblem problem={problem} />
      <button type="submit">Export</button>
      {state.status === "loading" && (
        <p role="status" className="loading">
          Exporting…
        </p>
      )}
      {state.status === "error" && <FailureMessage failure={state.failure} />}
      {state.status === "saved" && (
        <p role="status" className="success">
          Export released; the file was handed to the browser.
        </p>
      )}
      {state.status === "not-saved" && (
        <p role="status">Export released, but this browser cannot save the file.</p>
      )}
    </SafeForm>
  );
}

function CreateForm({ caseId, fetchImpl, onCreated }: { caseId: string; fetchImpl?: FetchLike; onCreated: () => void }) {
  const id = useId();
  const create = useApiCall<Report>(fetchImpl, REPORT_TIMEOUT_MS);
  const [format, setFormat] = useState<"pdf" | "xlsx">("pdf");
  const [entities, setEntities] = useState<EntityDraft[]>([newEntity()]);
  const [period, setPeriod] = useState<PeriodDraft>(() => recentPeriod(365)); // the last 12 months until changed
  const active = useActiveNumbers(caseId);
  const [windowSeconds, setWindowSeconds] = useState("");
  const [title, setTitle] = useState("");
  const [problem, setProblem] = useState<string | null>(null);

  const submit = async () => {
    const p = periodBody(period);
    let problemText = !p.ok ? p.problem : entityProblem(entities, 1, 10);
    const n = Number(windowSeconds);
    if (!problemText && windowSeconds.trim() !== "" && !(Number.isInteger(n) && n >= 1 && n <= 86_400)) {
      problemText = "The optional co-location window must be 1–86400 seconds.";
    }
    if (!problemText && title.length > 200) problemText = "The title is longer than 200 characters.";
    setProblem(problemText);
    if (!p.ok || problemText) return;
    const result = await create.run({
      method: "POST",
      path: `${casePrefix(caseId)}/reports`,
      body: {
        format,
        entities: entityBody(entities),
        time_from: p.time_from,
        time_to: p.time_to,
        ...(windowSeconds.trim() !== "" ? { window_seconds: n } : {}),
        ...(title.trim() ? { title: title.trim() } : {}),
      },
    });
    if (result.status === "success") onCreated();
  };

  return (
    <SafeForm label="Create report" onSubmit={() => void submit()}>
      <div className="field">
        <label htmlFor={`${id}-f`}>Format</label>
        <select id={`${id}-f`} value={format} onChange={(e) => setFormat(e.target.value as "pdf" | "xlsx")}>
          <option value="pdf">PDF – to read or print</option>
          <option value="xlsx">Excel – to analyse</option>
        </select>
      </div>
      <EntityFields entities={entities} onChange={setEntities} min={1} max={10} legend="Number or device" suggestions={active} />
      <PeriodFields period={period} onChange={setPeriod} />
      <details className="more-filters" data-section="more-options">
        <summary>More options</summary>
        <label htmlFor={`${id}-w`}>Co-location window in seconds (optional)</label>
        <input id={`${id}-w`} type="number" min={1} max={86400} value={windowSeconds} onChange={(e) => setWindowSeconds(e.target.value)} />
        <label htmlFor={`${id}-t`}>Title (optional)</label>
        <input id={`${id}-t`} type="text" maxLength={200} autoComplete="off" value={title} onChange={(e) => setTitle(e.target.value)} />
      </details>
      <FormProblem problem={problem} />
      <button type="submit">Create report</button>
      <CallStatus state={create.state} label="Creating report…" />
      {create.state.status === "success" && (
        <div role="status" className="success">
          <p>
            Report created (HTTP {create.state.httpStatus}): {text(create.state.envelope.data.report_id)} · certified:{" "}
            {create.state.envelope.data.certified === true ? "yes" : "no"}
          </p>
          <ServerNotices meta={create.state.envelope.meta} />
        </div>
      )}
    </SafeForm>
  );
}


/** Live preview: fetches the stored report content through the API client on request (the server records the access). */
function PreviewPanel({ caseId, report, fetchImpl }: { caseId: string; report: Report | null; fetchImpl?: FetchLike }) {
  const [state, setState] = useState<{ status: "idle" | "loading" | "unsupported" | "no-viewer" } | { status: "ready"; url: string } | { status: "error"; failure: ApiFailure }>({ status: "idle" });
  const reportId = report?.report_id ?? null;
  useEffect(() => {
    setState({ status: "idle" });
  }, [reportId]);
  useEffect(() => {
    if (state.status !== "ready") return undefined;
    const url = state.url;
    return () => {
      if (typeof URL.revokeObjectURL === "function") URL.revokeObjectURL(url);
    };
  }, [state]);

  if (!report) return null;
  const load = async () => {
    if (report.format === "xlsx") {
      setState({ status: "unsupported" });
      return;
    }
    if (typeof URL.createObjectURL !== "function") {
      setState({ status: "no-viewer" });
      return;
    }
    setState({ status: "loading" });
    const result = await callBlob({ method: "GET", path: reportContentPath(caseId, report.report_id) }, fetchImpl, REPORT_TIMEOUT_MS);
    if (!result.ok) {
      setState({ status: "error", failure: result.failure });
      return;
    }
    setState({ status: "ready", url: URL.createObjectURL(new Blob([result.blob], { type: "application/pdf" })) });
  };
  return (
    <div data-section="report-preview" data-preview={state.status}>
      <dl className="facts">
        <dt>Report</dt>
        <dd>{report.report_id}</dd>
        <dt>Format · size</dt>
        <dd>
          {report.format === "xlsx" ? "Excel" : "PDF"} · {fileSize(report.size_bytes)}
        </dd>
        <dt>SHA-256</dt>
        <dd>
          <code className="hash">{text(report.content_sha256)}</code>
        </dd>
      </dl>
      <button type="button" onClick={() => void load()} disabled={state.status === "loading"}>
        {state.status === "ready" ? "Reload preview" : "Preview report"}
      </button>
      {state.status === "loading" && (
        <p role="status" className="loading">
          Loading preview…
        </p>
      )}
      {state.status === "unsupported" && <p className="hint">Preview is available for PDF reports only. Use Download for XLSX.</p>}
      {state.status === "no-viewer" && <p className="hint">This browser cannot show a preview. Use Download.</p>}
      {state.status === "error" && <FailureMessage failure={state.failure} />}
      {state.status === "ready" && <iframe className="report-frame" title="Report preview" src={state.url} />}
    </div>
  );
}

export function ReportsScreen({ caseId, fetchImpl }: { caseId: string; fetchImpl?: FetchLike }) {
  const list = useApiCall<Report[]>(fetchImpl);
  const [exporting, setExporting] = useState<string | null>(null);
  const [previewId, setPreviewId] = useState<string | null>(null);
  const { run } = list;
  const load = useCallback(() => {
    void run({ method: "GET", path: `${casePrefix(caseId)}/reports` });
  }, [caseId, run]);
  useEffect(load, [load]);

  const reports = list.state.status === "success" ? asArray<Report>(list.state.envelope.data) : null;

  return (
    <ScreenFrame view="reports" caseId={caseId} title="Reports">
      <NotCertifiedNotice />
      <div className={previewId ? "report-workspace has-preview" : "report-workspace"}>
      <div className="report-main">
      <section className="panel" aria-labelledby="report-create-h">
        <h3 id="report-create-h">Create a report</h3>
        <CreateForm caseId={caseId} fetchImpl={fetchImpl} onCreated={load} />
      </section>
      <section className="panel" aria-labelledby="report-history-h">
        <div className="section-head">
          <h3 id="report-history-h">Report history</h3>
          <button type="button" onClick={load}>
            Refresh history
          </button>
        </div>
        <CallStatus state={list.state} />
        {reports && reports.length === 0 && <EmptyState>No reports have been created for this case.</EmptyState>}
        {reports && reports.length > 0 && (
          <div className="table-scroll"><table className="data-table">
            <thead>
              <tr>
                <th>Created</th>
                <th>Format</th>
                <th>Status</th>
                <th>Size</th>
                <th>SHA-256</th>
                <th>Integrity</th>
                <th>Actions</th>
              </tr>
            </thead>
            <tbody>
              {reports.map((r) => (
                <tr key={r.report_id} className={previewId === r.report_id ? "selected" : undefined}>
                  <td className="nowrap" title={text(r.created_at)}>{shortWhen(r.created_at)}</td>
                  <td>{r.format === "xlsx" ? "Excel" : "PDF"}</td>
                  <td>
                    {text(r.status).replace(/^./, (c) => c.toUpperCase())}{" "}
                    <span className={r.certified === true ? "chip" : "chip chip-warn"}>{r.certified === true ? "Certified" : "Not certified"}</span>
                  </td>
                  <td className="nowrap">{fileSize(r.size_bytes)}</td>
                  <td>
                    {r.content_sha256 ? (
                      <details className="hash-fold">
                        <summary><code className="hash" title="Show the full SHA-256">{r.content_sha256.slice(0, 12)}…</code></summary>
                        <code className="hash">{r.content_sha256}</code>
                      </details>
                    ) : "–"}
                  </td>
                  <td>{isUuid(r.report_id) ? <IntegrityCell target={reportTarget(r.report_id, fetchImpl)} label={`report ${r.report_id.slice(0, 8)}`} /> : "–"}</td>
                  <td>
                    {isUuid(r.report_id) ? (
                      <>
                        <DownloadButton caseId={caseId} report={r} fetchImpl={fetchImpl} />{" "}
                        <button type="button" onClick={() => setPreviewId(r.report_id)}>
                          Preview
                        </button>{" "}
                        <button type="button" onClick={() => setExporting(r.report_id)} title="Release a copy with a recorded justification">
                          Export with justification…
                        </button>
                      </>
                    ) : (
                      "–"
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table></div>
        )}
        {exporting && reports && reports.find((r) => r.report_id === exporting) && (
          <section className="panel" aria-label="Export">
            <h4>Export report {exporting}</h4>
            <ExportForm
              key={exporting}
              caseId={caseId}
              report={reports.find((r) => r.report_id === exporting) as Report}
              fetchImpl={fetchImpl}
            />
          </section>
        )}
      </section>
      </div>
      {previewId && (
        <aside className="panel report-preview" aria-labelledby="report-preview-h">
          <div className="section-head">
            <h3 id="report-preview-h">Report preview</h3>
            <button type="button" onClick={() => setPreviewId(null)}>Close preview</button>
          </div>
          <PreviewPanel
            key={previewId}
            caseId={caseId}
            report={reports?.find((r) => r.report_id === previewId) ?? null}
            fetchImpl={fetchImpl}
          />
        </aside>
      )}
      </div>
    </ScreenFrame>
  );
}
