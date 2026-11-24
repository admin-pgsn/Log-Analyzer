import { AlertTriangle, ListChecks, Loader2, Play, RefreshCw } from "lucide-react";
import { useEffect, useState } from "react";
import { Link, useLocation, useParams } from "react-router";

import {
  Card, DemoDataNotice, ErrorNotice, InfoNotice, ImportStepper, Loading, NotFound, PageHeader, ProgressBar, StatusBadge,
} from "../../components/cdr-import/ui";
import { ImportStatusBar } from "../../components/cdr-import/ImportStatus";
import { useAsync } from "../../hooks/cdr-import/useAsync";
import { errorMessage } from "../../api/cdr-import/apiClient";
import { IS_DEMO_DATA, getImport, processImport, processSourceFile } from "../../api/cdr-import/importsService";
import { useAppState } from "../../state/cdr-import/AppState";
import type { ProcessRequest, SkippedFile } from "../../types/cdr-import/api";
import { assessOutcome } from "../../lib/cdr-import/importOutcome";
import { fileProgress, formatDateTime, formatNumber, shortId } from "../../lib/cdr-import/format";
import { withBase } from "../../lib/cdr-import/basePath"; // CDR-HOST: plain anchors to other apps need the /cdr-ui prefix
import { attemptMapping, countsOverlap, requestFromAttempt, retryableFiles } from "../../lib/cdr-import/retryRequest";

const TERMINAL = new Set(["completed", "completed_with_errors", "failed", "rejected"]);
const POLL_MS = 3000;

interface NavState { processError?: string | null; pendingRequest?: ProcessRequest | null }

export function ImportProgressPage() {
  const { importId = "" } = useParams();
  const location = useLocation();
  const navState = (location.state ?? {}) as NavState;
  // The wizard (and a mapping retry) navigate here with this state; opening the page from Import history does not.
  const fromWizard = location.state != null && "processError" in (location.state as object);
  const { selectedCase } = useAppState();
  const [reloadKey, setReloadKey] = useState(0);
  const [processing, setProcessing] = useState(false);
  const [actionError, setActionError] = useState<string | null>(navState.processError ?? null);
  const [skipped, setSkipped] = useState<SkippedFile[]>([]);
  const { data: batch, loading, error } = useAsync(() => getImport(importId), [importId, reloadKey]);

  const active = batch?.status === "processing" || !!batch?.background_job; // a queued or running background job keeps the page polling
  useEffect(() => {
    if (IS_DEMO_DATA || !active) return;
    const timer = setTimeout(() => setReloadKey((k) => k + 1), POLL_MS);
    return () => clearTimeout(timer);
  }, [active, batch]);

  if (loading && !batch) return <Loading />;
  if (error) return <ErrorNotice title="Could not load the import." message={error} />;
  if (!batch) return <NotFound what="Import" />;

  const done = batch.files.filter((f) => TERMINAL.has(f.status)).length;
  const overall = batch.files.length ? Math.round((done / batch.files.length) * 100) : 0;
  const processable = batch.files.some((f) => f.status === "received" || f.status === "failed");
  const onlyReceived = batch.files.every((f) => f.status === "received");
  const hasFailed = batch.files.some((f) => f.status === "failed");
  const finished = TERMINAL.has(batch.status);
  const outcome = assessOutcome({
    status: batch.status, fileCount: batch.file_count, filesFailed: batch.files.filter((f) => f.status === "failed").length,
    total: batch.total_rows, accepted: batch.accepted_rows, rejected: batch.rejected_rows, duplicates: batch.duplicate_rows,
  });

  async function runProcessing() {
    setProcessing(true);
    setActionError(null);
    try {
      if (onlyReceived) {
        const result = await processImport(batch!.import_id, navState.pendingRequest ?? {});
        setSkipped(result.skipped ?? []);
      } else {
        // Retry each file with the settings and mapping of its own last attempt (not defaults),
        // so a transient failure (busy, interrupted) is retried exactly as it was requested.
        const problems: string[] = [];
        for (const file of retryableFiles(batch!)) {
          const request = file.status === "failed"
            ? requestFromAttempt(file, attemptMapping(file)) : (navState.pendingRequest ?? {});
          try {
            await processSourceFile(file.source_file_id, request);
          } catch (err) {
            problems.push(`${file.original_filename}: ${errorMessage(err)}`);
          }
        }
        if (problems.length) setActionError(problems.join(" "));
      }
    } catch (err) {
      setActionError(errorMessage(err));
    } finally {
      setProcessing(false);
      setReloadKey((k) => k + 1);
    }
  }

  return (
    <>
      <PageHeader
        title="Import Progress & Results"
        description={<>Import <code>{shortId(batch.import_id)}</code> · Case {batch.case_id} · started {formatDateTime(batch.started_at)}</>}
        crumbs={[{ label: "Data Import" }, { label: "Import History", to: "/imports" }, { label: "Progress" }]}
        actions={<>
          <button className="btn" disabled={IS_DEMO_DATA || loading} onClick={() => setReloadKey((k) => k + 1)}
                  title={IS_DEMO_DATA ? "Available with a configured backend" : undefined}>
            <RefreshCw size={15} className={loading ? "spin" : undefined} />Refresh
          </button>
          {processable && <button className={hasFailed ? "btn" : "btn btn-primary"} disabled={IS_DEMO_DATA || !processable || processing || !!batch.background_job}
                  onClick={runProcessing}
                  title={IS_DEMO_DATA ? "Available with a configured backend"
                    : hasFailed ? "Retry with the same settings (e.g. after a busy or transient error); use Correct mapping to change the mapping" : undefined}>
            {processing || batch.background_job ? <Loader2 size={15} className="spin" /> : <Play size={15} />}
            {processing || batch.background_job ? (batch.background_job === "queued" ? "Queued…" : "Processing…") : onlyReceived ? "Start processing" : "Retry failed files"}
          </button>}
          {hasFailed && !IS_DEMO_DATA && (
            <Link className="btn btn-primary" to={`/imports/${batch.import_id}/remap`}
                  title="Reopen Field Mapping for the failed file(s), re-validate, then retry">
              <ListChecks size={15} />Correct mapping &amp; retry
            </Link>
          )}
        </>}
      />
      {fromWizard && <ImportStepper current={3} />}
      <DemoDataNotice />
      {actionError && <ErrorNotice title="Processing request failed." message={actionError} />}
      {countsOverlap(batch) && (
        <InfoNotice>
          Recorded before 2026-11-08 under the earlier duplicate rule: duplicates were also counted as accepted and
          stored, so Accepted and Duplicates overlap for this import. The counts are shown as recorded; newer imports
          use separate counts (total = accepted + rejected + duplicates) and do not store duplicates.
        </InfoNotice>
      )}
      {skipped.length > 0 && (
        <ErrorNotice title={`${skipped.length} file(s) skipped.`}
                     message={skipped.map((s) => `${s.code}: ${s.message}`).join(" ")} />
      )}

      {finished ? (
        <ImportStatusBar
          label="Import result"
          readiness={outcome}
          counts={batch.file_count > 1 ? [
            { label: "Files", value: batch.file_count },
            { label: "Rows processed", value: formatNumber(batch.total_rows) },
            { label: "Accepted", value: formatNumber(batch.accepted_rows) },
            { label: "Rejected", value: formatNumber(batch.rejected_rows) },
            { label: "Duplicates", value: formatNumber(batch.duplicate_rows) },
          ] : []}
        />
      ) : (
        <Card title="Batch progress" actions={<StatusBadge status={batch.status} />}>
          <div style={{ display: "flex", alignItems: "center", gap: 14 }}>
            <div style={{ flex: 1 }}>
              <ProgressBar value={overall} large />
            </div>
            <strong>{overall}%</strong>
          </div>
          <div className="cell-muted" style={{ marginTop: 6, fontSize: 12.5 }}>
            {done} of {batch.file_count} file(s) finished
          </div>
        </Card>
      )}

      <Card title="Files" flush actions={
        <>
          {batch.rejected_rows > 0
            ? <Link className="btn btn-sm" to={`/imports/${batch.import_id}/errors`}><AlertTriangle size={14} />Validation errors ({formatNumber(batch.rejected_rows)})</Link>
            : <button type="button" className="btn btn-sm" disabled title="No row was rejected"><AlertTriangle size={14} />Validation errors (0)</button>}
          <Link className="btn btn-sm" to={`/imports/${batch.import_id}`}>Import details</Link>
        </>
      }>
        {batch.files.length === 0 ? <div className="empty">No files in this import.</div> : (
          <div className="table-wrap">
            <table className="table">
              <thead>
                <tr><th>File</th><th>Status</th><th style={{ minWidth: 140 }}>Progress</th>
                  <th className="num">Rows</th><th className="num">Accepted</th><th className="num">Rejected</th>
                  <th className="num">Duplicates</th><th>Message</th></tr>
              </thead>
              <tbody>
                {batch.files.map((file) => {
                  // Counts do not overlap: every processed row is accepted, rejected or a duplicate.
                  const processed = file.accepted_rows + file.rejected_rows + file.duplicate_rows;
                  const pct = fileProgress(file.status, processed, file.total_rows);
                  return (
                    <tr key={file.source_file_id}>
                      <td><div className="file-name">{file.original_filename}</div></td>
                      <td><StatusBadge status={file.status} /></td>
                      <td>
                        <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
                          <div style={{ flex: 1 }}>
                            <ProgressBar value={pct} tone={file.status === "failed" ? "danger" : pct === 100 ? "success" : undefined} />
                          </div>
                          <span className="cell-muted" style={{ fontSize: 12 }}>{pct}%</span>
                        </div>
                      </td>
                      <td className="num">{formatNumber(file.total_rows)}</td>
                      <td className="num">{formatNumber(file.accepted_rows)}</td>
                      <td className="num">{formatNumber(file.rejected_rows)}</td>
                      <td className="num">{formatNumber(file.duplicate_rows)}</td>
                      <td className={file.error_message ? undefined : "cell-muted"} style={{ maxWidth: 280 }}>
                        {file.error_message ? `${file.error_code}: ${file.error_message}` : "—"}
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        )}
      </Card>
      {!IS_DEMO_DATA && finished && batch.status !== "failed" && batch.accepted_rows > 0 && (
        <div style={{ marginTop: 18 }}>
        <Card title="Next steps">
          <div className="actions">
            {batch.case_id === selectedCase && (
              <a className="btn btn-primary" href={withBase("/search")}>Search this case&apos;s records</a>
            )}
            <a className={batch.case_id === selectedCase ? "btn" : "btn btn-primary"} href={withBase(`/cases/${encodeURIComponent(batch.case_id)}/evidence`)}>
              Verify the evidence files
            </a>
          </div>
        </Card>
        </div>
      )}
    </>
  );
}
