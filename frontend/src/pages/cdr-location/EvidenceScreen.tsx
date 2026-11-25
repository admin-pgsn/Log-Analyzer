/**
 * D3-13 Evidence integrity.
 *  - Stored D3 files (reports, DR-07): POST/GET /evidence/{id}/verifications
 *  - Imported source files: verified by the import module that stores them (see components/integrity.ts)
 * Results: pass | fail | unavailable with expected / observed SHA-256; history is append-only.
 *
 * The screen opens with ONE summary of the case (all intact / not yet checked / needs attention). The list of the case's
 * reports and imported files sits below it and opens by itself only when something needs attention.
 */
import { useCallback, useEffect, useState } from "react";

import { d1Api, type FetchLike } from "../../api/cdr-location/client";
import { casePrefix, query } from "../../api/cdr-location/request";
import { useApiCall } from "../../api/cdr-location/useApiCall";
import { CallStatus, EmptyState } from "../../components/cdr-location/ApiStatus";
import { asArray, isRef, isUuid, text, shortWhen } from "../../components/cdr-location/format";
import { asEnvelope, type CheckResult, type IntegrityTarget, type Verification, importedFileTarget, reportTarget, useIntegrity } from "../../components/cdr-location/integrity";
import { ScreenFrame } from "./common";

export type { Verification };

const RESULT_TEXT: Record<string, string> = {
  pass: "PASS – the observed SHA-256 matches the recorded value.",
  fail: "FAIL – the observed SHA-256 does NOT match the recorded value.",
  unavailable: "UNAVAILABLE – the content could not be read; integrity was not checked.",
};

function hashMatch(v: Verification): "identical" | "different" | "none" {
  if (!v.expected_sha256 || !v.observed_sha256) return "none";
  return v.expected_sha256.toLowerCase() === v.observed_sha256.toLowerCase() ? "identical" : "different";
}

export function VerificationResult({ v }: { v: Verification }) {
  const result = typeof v.result === "string" ? v.result : "unknown";
  return (
    <div className={`verification verification-${result}`} data-result={result}>
      <p>
        <strong>{RESULT_TEXT[result] ?? "Unknown result."}</strong>
      </p>
      <div className="hash-compare" data-section="hash-compare">
        <div>
          <span className="sub">Expected SHA-256 (recorded)</span>
          <code className="hash">{text(v.expected_sha256)}</code>
        </div>
        <div>
          <span className="sub">Observed SHA-256 (re-read)</span>
          <code className="hash">{text(v.observed_sha256)}</code>
        </div>
        <p className="hint" data-hash-match={hashMatch(v)}>
          {hashMatch(v) === "identical"
            ? "The two values are identical."
            : hashMatch(v) === "different"
              ? "The two values differ."
              : "No observed value to compare (content not read)."}
        </p>
      </div>
      <dl className="facts">
        <dt>Reason</dt>
        <dd>{text(v.reason)}</dd>
        <dt>Size (bytes)</dt>
        <dd>{text(v.size_bytes)}</dd>
        <dt>Method</dt>
        <dd>{text(v.method)}</dd>
        <dt>Verified by / at</dt>
        <dd>
          {text(v.verified_by)} · {text(v.verified_at)}
        </dd>
        <dt>Verification id</dt>
        <dd>{text(v.verification_id)}</dd>
      </dl>
    </div>
  );
}

function History({ items }: { items: Verification[] }) {
  if (!items.length) return <EmptyState>No verifications recorded yet.</EmptyState>;
  const count = (r: string) => items.filter((i) => i.result === r).length;
  return (
    <div className="table-scroll" data-section="verification-history">
    <p className="hint" data-section="history-summary">
      {items.length} run{items.length === 1 ? "" : "s"} recorded: {count("pass")} pass · {count("fail")} fail · {count("unavailable")} unavailable.
    </p>
    <table className="data-table">
      <caption>Verification history (append-only, oldest first)</caption>
      <thead>
        <tr>
          <th>Verified at</th>
          <th>By</th>
          <th>Result</th>
          <th>Reason</th>
          <th>Expected SHA-256</th>
          <th>Observed SHA-256</th>
        </tr>
      </thead>
      <tbody>
        {items.map((v, i) => (
          <tr key={v.verification_id ?? i} data-result={text(v.result)}>
            <td>{text(v.verified_at)}</td>
            <td>{text(v.verified_by)}</td>
            <td>{text(v.result)}</td>
            <td>{text(v.reason)}</td>
            <td>
              <code className="hash">{text(v.expected_sha256)}</code>
            </td>
            <td>
              <code className="hash">{text(v.observed_sha256)}</code>
            </td>
          </tr>
        ))}
      </tbody>
    </table>
    </div>
  );
}

type ReportItem = { report_id?: string; format?: string; created_at?: string; size_bytes?: number; content_sha256?: string };
type CustodyEvent = { event_type?: string; occurred_at?: string; target?: { type?: string; id?: string }; details?: { file_format?: string } | null };

type EvidenceItem = {
  key: string;
  kind: "report" | "source";
  id: string;
  title: string;
  detail: string;
  when: string;
};

const MAX_ITEMS = 100;
const day = (iso?: string) =>
  (iso ? `${iso.replace("T", " ").slice(0, 16)}${/(\+00:00|Z)$/.test(iso) ? " UTC" : ""}` : "–");  // the server sends UTC

/** Imported files of the case, from its chain of custody: one item per source file (receipt time and format from its events). */
export function sourceItems(events: CustodyEvent[]): EvidenceItem[] {
  const files = new Map<string, { received: string; format: string }>();
  for (const e of events) {
    const t = e.target;
    if (t?.type !== "source_file" || !t.id || !isRef(t.id)) continue;
    const known = files.get(t.id);
    const at = e.occurred_at ?? "";
    const format = e.details?.file_format ?? known?.format ?? "";
    files.set(t.id, { received: known && known.received && known.received < at ? known.received : at, format: format || known?.format || "" });
  }
  return [...files.entries()]
    .sort((a, b) => (a[1].received < b[1].received ? 1 : -1))
    .map(([id, f]) => ({
      key: `source:${id}`, kind: "source" as const, id,
      title: `Imported file${f.format ? ` (${f.format.toUpperCase()})` : ""}`,
      detail: `received ${day(f.received)}`, when: f.received,
    }));
}

export function reportItems(reports: ReportItem[]): EvidenceItem[] {
  return reports
    .filter((r) => isUuid(r.report_id))
    .map((r) => ({
      key: `report:${r.report_id}`, kind: "report" as const, id: r.report_id as string,
      title: `Report (${(r.format ?? "file").toUpperCase()})`,
      detail: `created ${day(r.created_at)}${typeof r.size_bytes === "number" ? ` · ${Math.round(r.size_bytes / 1024)} KB` : ""}`,
      when: r.created_at ?? "",
    }));
}

/** Where an item is verified: reports by D3, imported files by the import module. */
export function targetOf(item: EvidenceItem, fetchImpl?: FetchLike): IntegrityTarget {
  return item.kind === "report" ? reportTarget(item.id, fetchImpl) : importedFileTarget(item.id, fetchImpl);
}

export type RowStatus = "loading" | "never" | CheckResult;

const STATUS_TEXT: Record<string, string> = { pass: "INTACT", fail: "FAILED", unavailable: "NOT READABLE", error: "NOT CHECKED" };

/** A compact result chip (last verification of one item). */
export function IntegrityChip({ v }: { v: Verification | null }) {
  if (!v) return <span className="sub">Not verified yet</span>;
  const result = typeof v.result === "string" ? v.result : "unknown";
  return (
    <>
      <span className="result-chip" data-result={result}>{STATUS_TEXT[result] ?? result.toUpperCase()}</span>{" "}
      <span className="sub" title={v.verified_at ?? undefined}>{v.verified_at ? `checked ${shortWhen(v.verified_at)}` : "just now"}</span>
    </>
  );
}

/** A "Verify" button with the last result next to it, for a list that has a file per row (the report history). */
export function IntegrityCell({ target, label }: { target: IntegrityTarget; label: string }) {
  const { latest, run, busy, history } = useIntegrity(target);
  return (
    <span className="integrity-cell">
      {history.state.status === "loading" ? <span className="sub">checking…</span> : <IntegrityChip v={latest} />}{" "}
      <button type="button" onClick={() => void run()} disabled={busy} aria-label={`Verify integrity of ${label}`}>
        {busy ? "Verifying…" : "Verify"}
      </button>
    </span>
  );
}

function EvidenceRow({ item, runAll, fetchImpl, onStatus, onDelete }: {
  item: EvidenceItem; runAll: number; fetchImpl?: FetchLike; onStatus: (key: string, status: RowStatus, at?: string) => void;
  onDelete?: () => void;
}) {
  const [open, setOpen] = useState(false);
  const { history, verify, past, result, latest, run, busy } = useIntegrity(targetOf(item, fetchImpl));

  // A single Verify opens the row's result; "Verify all" leaves the rows collapsed (the summary and the chips tell the outcome).
  const verifyOne = useCallback(async () => {
    setOpen(true);
    await run();
  }, [run]);
  useEffect(() => { if (runAll > 0) void run(); }, [runAll]); // eslint-disable-line react-hooks/exhaustive-deps

  const status: RowStatus = history.state.status === "loading" || history.state.status === "idle" ? "loading"
    : latest ? ((latest.result as CheckResult) ?? "error") : history.state.status === "error" ? "error" : "never";
  const checkedAt = latest?.verified_at;
  useEffect(() => { onStatus(item.key, status, checkedAt); }, [item.key, status, checkedAt, onStatus]);

  return (
    <>
      <tr data-evidence={item.kind} data-result={latest?.result ?? "none"}>
        <td><strong>{item.title}</strong><br /><span className="sub">{item.detail}</span></td>
        <td><code className="hash" title={item.id}>{item.id.slice(0, 8)}</code></td>
        <td>{status === "loading" ? <span className="sub">checking…</span> : <IntegrityChip v={latest} />}</td>
        <td className="row-actions">
          <button type="button" onClick={() => void verifyOne()} disabled={busy} aria-label={`Verify ${item.title} ${item.id.slice(0, 8)}`}>{busy ? "Verifying…" : "Verify"}</button>
          <button type="button" onClick={() => setOpen(!open)} aria-expanded={open} aria-label={`Details of ${item.title} ${item.id.slice(0, 8)}`}>{open ? "Hide" : "Details"}</button>
          {onDelete && <button type="button" onClick={onDelete} aria-label={`Delete ${item.title} ${item.id.slice(0, 8)}`}>Delete</button>}
        </td>
      </tr>
      {open && (
        <tr className="evidence-detail">
          <td colSpan={4}>
            <CallStatus state={verify.state} label="Verifying…" />
            {verify.state.status === "success" && result && <VerificationResult v={result} />}
            <CallStatus state={history.state} label="Loading history…" />
            {past && <History items={past} />}
          </td>
        </tr>
      )}
    </>
  );
}

export type SummaryLevel = "loading" | "empty" | "ok" | "never" | "unavailable" | "fail";

/** One sentence about the whole case from the status of every item. Failed beats not-readable beats not-yet-checked. */
export function summarise(statuses: RowStatus[], oldestCheck?: string | null): { level: SummaryLevel; title: string; detail: string } {
  const n = statuses.length;
  const count = (s: RowStatus) => statuses.filter((x) => x === s).length;
  if (n === 0) return { level: "empty", title: "No evidence yet", detail: "No file has been imported and no report has been created for this case." };
  if (statuses.includes("loading")) return { level: "loading", title: "Checking the evidence of this case…", detail: "" };
  // The banner is built from each item's LAST recorded check, so it says how old that is: a stored file can become unreadable later.
  const fresh = oldestCheck ? ` Based on the last check of each item (oldest: ${day(oldestCheck)}). Select Verify all to re-check now.` : "";
  const counts = `${n} item${n === 1 ? "" : "s"}: ${count("pass")} intact · ${count("fail")} failed · ${count("unavailable") + count("error")} could not be checked · ${count("never")} not verified yet`;
  if (count("fail") > 0) {
    return {
      level: "fail",
      title: `${count("fail")} item${count("fail") === 1 ? "" : "s"} failed the integrity check`,
      detail: `The stored file no longer matches the fingerprint recorded when it was received. Report this to your supervisor. ${counts}.${fresh}`,
    };
  }
  if (count("unavailable") + count("error") > 0) {
    return {
      level: "unavailable",
      title: `${count("unavailable") + count("error")} item${count("unavailable") + count("error") === 1 ? "" : "s"} could not be checked`,
      detail: `The stored file could not be read, so its integrity is not confirmed. ${counts}.${fresh}`,
    };
  }
  if (count("never") > 0) {
    return { level: "never", title: `${count("never")} item${count("never") === 1 ? "" : "s"} not verified yet`, detail: `Select Verify all to check them now. ${counts}.${fresh}` };
  }
  return { level: "ok", title: n === 1 ? "The evidence of this case is intact" : `All ${n} items of this case are intact`, detail: `Each stored file was identical to the one recorded when it was received at its last check.${fresh}` };
}

function EvidenceList({ caseId, fetchImpl }: { caseId: string; fetchImpl?: FetchLike }) {
  const reports = useApiCall<ReportItem[]>(fetchImpl);
  const custody = useApiCall<CustodyEvent[]>(fetchImpl);
  const { run: runReports } = reports;
  const { run: runCustody } = custody;
  const [runAll, setRunAll] = useState(0);
  const [statuses, setStatuses] = useState<Record<string, { status: RowStatus; at?: string }>>({});
  const [showAll, setShowAll] = useState(false);
  // Imported files withdrawn as "not required" (kept as a record, left out of the list and of Verify all).
  const withdrawnCall = useApiCall<{ source_file_id?: string }[]>(asEnvelope(fetchImpl));
  const withdrawCall = useApiCall<unknown>(asEnvelope(fetchImpl));
  const { run: runWithdrawn } = withdrawnCall;
  const { run: runWithdraw } = withdrawCall;

  useEffect(() => {
    void runReports({ method: "GET", path: `${casePrefix(caseId)}/reports` });
    void runCustody({ method: "GET", path: `${casePrefix(caseId)}/custody${query({ limit: 200 })}` });
  }, [caseId, runReports, runCustody]);

  const allSourceIds = custody.state.status === "success"
    ? sourceItems(asArray<CustodyEvent>(custody.state.envelope.data)).map((i) => i.id) : [];
  const allSourceKey = allSourceIds.join(",");
  useEffect(() => {
    if (allSourceKey) void runWithdrawn({ method: "GET", path: d1Api(`/api/source-files/withdrawn/list?ids=${encodeURIComponent(allSourceKey)}`) });
  }, [allSourceKey, runWithdrawn]);
  const withdrawnIds = new Set(withdrawnCall.state.status === "success"
    ? asArray<{ source_file_id?: string }>(withdrawnCall.state.envelope.data).map((w) => w.source_file_id) : []);

  const deleteItem = useCallback(async (item: EvidenceItem) => {
    const reason = window.prompt(
      `Delete "${item.title}" ${item.id.slice(0, 8)} from the evidence checks of this case?\n\n` +
      "It will no longer be listed or verified. The original record and its history stay in the audit trail.\n\n" +
      "Reason (required, at least 5 characters):");
    if (reason === null) return;
    if (reason.trim().length < 5) { window.alert("A reason of at least 5 characters is required."); return; }
    const call = await runWithdraw({ method: "POST", path: d1Api(`/api/source-files/${encodeURIComponent(item.id)}/withdraw`), body: { reason: reason.trim() } });
    if (call.status !== "success") { window.alert("The item could not be deleted. Please try again."); return; }
    setStatuses((s) => { const { [item.key]: _gone, ...rest } = s; return rest; });
    void runWithdrawn({ method: "GET", path: d1Api(`/api/source-files/withdrawn/list?ids=${encodeURIComponent(allSourceKey)}`) });
  }, [runWithdraw, runWithdrawn, allSourceKey]);

  const onStatus = useCallback(
    (key: string, status: RowStatus, at?: string) =>
      setStatuses((s) => (s[key]?.status === status && s[key]?.at === at ? s : { ...s, [key]: { status, at } })),
    [],
  );

  const reportList = reports.state.status === "success" ? reportItems(asArray<ReportItem>(reports.state.envelope.data)) : [];
  const sourceList = custody.state.status === "success"
    ? sourceItems(asArray<CustodyEvent>(custody.state.envelope.data)).filter((i) => !withdrawnIds.has(i.id)) : [];
  const items = [...sourceList, ...reportList].slice(0, MAX_ITEMS);
  const withdrawnPending = allSourceIds.length > 0 && (withdrawnCall.state.status === "idle" || withdrawnCall.state.status === "loading") && withdrawnIds.size === 0;
  const listsLoading = reports.state.status === "loading" || custody.state.status === "loading" || reports.state.status === "idle" || custody.state.status === "idle" || withdrawnPending;
  const listsFailed = reports.state.status === "error" || custody.state.status === "error";
  const checkTimes = items.map((i) => statuses[i.key]?.at).filter((t): t is string => Boolean(t)).sort();
  const summary = summarise(items.map((i) => statuses[i.key]?.status ?? "loading"), checkTimes[0] ?? null);
  const needsAttention = summary.level === "fail" || summary.level === "unavailable";

  return (
    <section className="panel evidence-list" aria-label="Evidence of this case">
      {listsLoading ? (
        <p role="status" className="loading">Checking the evidence of this case…</p>
      ) : (
        <>
          {!listsFailed || items.length > 0 ? (
            <div className={`integrity-summary integrity-${summary.level}`} role="status" aria-label="Evidence integrity" data-level={summary.level}>
              <div>
                <strong>{summary.title}</strong>
                {summary.detail && <p>{summary.detail}</p>}
              </div>
              <button type="button" className="primary" disabled={items.length === 0}
                      onClick={() => { setStatuses({}); setRunAll((n) => n + 1); }}>
                Verify all
              </button>
            </div>
          ) : null}
        </>
      )}
      <CallStatus state={reports.state} label="Loading reports…" />
      <CallStatus state={custody.state} label="Loading imported files…" />
      {!listsLoading && items.length === 0 && !listsFailed && (
        <EmptyState>No evidence is recorded for this case yet. Import a file or create a report first.</EmptyState>
      )}
      {items.length > 0 && (
        <details className="evidence-all" open={showAll || needsAttention} onToggle={(e) => setShowAll((e.currentTarget as HTMLDetailsElement).open)}>
          <summary>{needsAttention ? "Items of this case" : `Show all ${items.length} items`}</summary>
          <div className="table-scroll">
            <table className="data-table evidence-table">
              <caption className="visually-hidden">Imported files and reports of case {caseId}</caption>
              <thead><tr><th>Item</th><th>Id</th><th>Last verification</th><th><span className="visually-hidden">Actions</span></th></tr></thead>
              <tbody>
                {items.map((item) => (
                  <EvidenceRow key={item.key} item={item} runAll={runAll} fetchImpl={fetchImpl} onStatus={onStatus}
                               onDelete={item.kind === "source" ? () => void deleteItem(item) : undefined} />
                ))}
              </tbody>
            </table>
          </div>
        </details>
      )}
    </section>
  );
}

export function EvidenceScreen({ caseId, fetchImpl }: { caseId: string; fetchImpl?: FetchLike }) {
  return (
    <ScreenFrame view="evidence" caseId={caseId}>
      <p className="hint">
        An integrity check re-reads each stored file and compares its SHA-256 fingerprint with the value recorded when it was
        received. <strong>Intact</strong> means the file is identical to the original. Every check is recorded and cannot be
        changed.
      </p>
      <EvidenceList caseId={caseId} fetchImpl={fetchImpl} />
    </ScreenFrame>
  );
}
