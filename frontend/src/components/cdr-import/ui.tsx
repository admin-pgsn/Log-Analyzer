/** Small shared UI building blocks used by every Developer 1 screen. */
import { AlertTriangle, CheckCircle2, Copy, FileCheck2, FlaskConical, Info, Search, ShieldCheck, XCircle } from "lucide-react";
import type { LucideIcon } from "lucide-react";
import { useState, type ReactNode } from "react";
import { Link } from "react-router";

import { useAsync } from "../../hooks/cdr-import/useAsync";
import { ApiError, errorMessage } from "../../api/cdr-import/apiClient";
import { type IntegrityCheck, IS_DEMO_DATA, getCustodyLog, verifyIntegrity } from "../../api/cdr-import/importsService";
import type { FileStatus, ImportStatus, Severity, SourceFile } from "../../types/cdr-import/api";
import { formatBytes, formatDateTime, formatNumber, statusLabel } from "../../lib/cdr-import/format";

export function PageHeader({ title, description, crumbs, actions }: {
  title: string;
  description?: ReactNode;
  crumbs?: Array<{ label: string; to?: string }>;
  actions?: ReactNode;
}) {
  return (
    <div className="page-header">
      <div>
        {crumbs && (
          <div className="breadcrumbs">
            {crumbs.map((c, i) => (
              <span key={c.label}>
                {c.to ? <Link to={c.to}>{c.label}</Link> : c.label}
                {i < crumbs.length - 1 && " / "}
              </span>
            ))}
          </div>
        )}
        <h1>{title}</h1>
        {description && <p>{description}</p>}
      </div>
      {actions && <div className="actions">{actions}</div>}
    </div>
  );
}

export function Card({ title, hint, actions, children, flush }: {
  title?: ReactNode;
  hint?: ReactNode;
  actions?: ReactNode;
  children: ReactNode;
  flush?: boolean;
}) {
  return (
    <section className="card">
      {(title || actions) && (
        <div className="card-header">
          <div>
            {title && <h2>{title}</h2>}
            {hint && <div className="hint">{hint}</div>}
          </div>
          {actions && <div className="actions">{actions}</div>}
        </div>
      )}
      <div className={`card-body${flush ? " flush" : ""}`}>{children}</div>
    </section>
  );
}

export function StatCard({ label, value, icon: Icon, tone = "info" }: {
  label: string;
  value: ReactNode;
  icon: LucideIcon;
  tone?: "info" | "success" | "danger" | "warning" | "neutral";
}) {
  return (
    <div className="stat">
      <div className={`stat-icon tone-${tone}`}><Icon size={19} /></div>
      <div>
        <div className="stat-label">{label}</div>
        <div className="stat-value">{value}</div>
      </div>
    </div>
  );
}

const STATUS_TONE: Record<string, string> = {
  pending: "neutral", received: "neutral", processing: "info", completed: "success",
  completed_with_errors: "warning", failed: "danger", rejected: "danger",
};

export function StatusBadge({ status }: { status: ImportStatus | FileStatus }) {
  return (
    <span className={`badge tone-${STATUS_TONE[status] ?? "neutral"}`}>
      <span className="badge-dot" />{statusLabel(status)}
    </span>
  );
}

export function SeverityBadge({ severity }: { severity: Severity }) {
  return <span className={`badge tone-${severity === "error" ? "danger" : "warning"}`}>{severity}</span>;
}

export function ProgressBar({ value, tone, large }: {
  value: number; tone?: "success" | "danger"; large?: boolean;
}) {
  return (
    <div className={`progress${large ? " progress-lg" : ""}`} role="progressbar"
         aria-valuenow={value} aria-valuemin={0} aria-valuemax={100}>
      <div className={`progress-bar${tone ? ` ${tone}` : ""}`} style={{ width: `${value}%` }} />
    </div>
  );
}

const STEPS = ["Upload files", "Import settings", "Mapping & validation", "Progress & results"];

export function ImportStepper({ current }: { current: number }) {
  return (
    <ol className="stepper" aria-label="Import steps" style={{ listStyle: "none", margin: "0 0 18px" }}>
      {STEPS.map((label, i) => (
        <li key={label} className={`step${i === current ? " active" : ""}${i < current ? " done" : ""}`}
            aria-current={i === current ? "step" : undefined}>
          <span className="step-num">{i + 1}</span>
          <span>{label}</span>
          {i < STEPS.length - 1 && <span className="step-line" />}
        </li>
      ))}
    </ol>
  );
}

/** Shown on every screen that displays demonstration data. */
export function DemoDataNotice() {
  if (!IS_DEMO_DATA) return null;
  return (
    <div className="notice notice-demo" role="note" style={{ marginBottom: 18 }}>
      <FlaskConical size={16} style={{ flexShrink: 0, marginTop: 1 }} />
      <span><strong>Demonstration data.</strong> Records, imports and errors on this screen are
        synthetic placeholders, not backend results. Backend integration is pending.</span>
    </div>
  );
}

export function InfoNotice({ children }: { children: ReactNode }) {
  return (
    <div className="notice notice-info" role="note">
      <Info size={16} style={{ flexShrink: 0, marginTop: 1 }} />
      <span>{children}</span>
    </div>
  );
}

export function ErrorNotice({ title, message }: { title: string; message: string }) {
  return (
    <div className="notice notice-danger" role="alert" style={{ marginBottom: 18 }}>
      <span><strong>{title}</strong> {message}</span>
    </div>
  );
}

export function SearchInput({ value, onChange, placeholder }: {
  value: string; onChange: (v: string) => void; placeholder: string;
}) {
  return (
    <div className="search">
      <Search size={15} />
      <input className="input input-sm" type="search" value={value} placeholder={placeholder}
             aria-label={placeholder} onChange={(e) => onChange(e.target.value)} />
    </div>
  );
}

export function Pagination({ page, pageSize, total, onPage }: {
  page: number; pageSize: number; total: number; onPage: (p: number) => void;
}) {
  const pages = Math.max(1, Math.ceil(total / pageSize));
  const from = total === 0 ? 0 : page * pageSize + 1;
  const to = Math.min(total, (page + 1) * pageSize);
  return (
    <div className="pagination">
      <span>Showing {from}–{to} of {total}</span>
      <div className="actions">
        <button className="btn btn-sm" disabled={page === 0} onClick={() => onPage(page - 1)}>Previous</button>
        <span>Page {page + 1} of {pages}</span>
        <button className="btn btn-sm" disabled={page >= pages - 1} onClick={() => onPage(page + 1)}>Next</button>
      </div>
    </div>
  );
}

export function Loading() {
  return <div className="empty">Loading…</div>;
}

export function NotFound({ what }: { what: string }) {
  return <div className="empty">{what} not found.</div>;
}

export type CheckLevel = "ok" | "warn" | "bad";

/** Plain-language readiness list: what is fine, what needs attention, what blocks the next step. */
export function Checklist({ items }: { items: Array<{ level: CheckLevel; text: ReactNode }> }) {
  return (
    <ul className="checklist">
      {items.map((item, i) => (
        <li key={i}>
          <span className={`ck ${item.level}`} aria-label={item.level === "ok" ? "OK" : item.level === "warn" ? "Warning" : "Blocking"}>
            {item.level === "ok" ? <CheckCircle2 size={16} /> : item.level === "warn" ? <AlertTriangle size={16} /> : <XCircle size={16} />}
          </span>
          <span>{item.text}</span>
        </li>
      ))}
    </ul>
  );
}

/** Evidence details of one preserved source file: name, SHA-256, rows, import status, chain-of-custody status. */
export function EvidencePanel({ file }: { file: SourceFile }) {
  const [reload, setReload] = useState(0);
  const custody = useAsync(() => getCustodyLog(file.source_file_id), [file.source_file_id, reload]);
  const [copied, setCopied] = useState(false);
  const [check, setCheck] = useState<{ state: "idle" | "running" | "done" | "error"; result?: IntegrityCheck; message?: string }>({ state: "idle" });
  // The last integrity check, from the custody chain (the importer records every re-hash there).
  const lastCheck = [...(custody.data?.events ?? [])].reverse().find((e) => e.event_type === "integrity_verified" || e.event_type === "integrity_failed");

  async function runCheck() {
    setCheck({ state: "running" });
    try {
      const result = await verifyIntegrity(file.source_file_id);
      setCheck({ state: "done", result });
      setReload((n) => n + 1);  // the new custody event
    } catch (error) {
      setCheck({
        state: "error",
        message: error instanceof ApiError && error.status === 409
          ? "The file is being processed. Try again in a moment." : errorMessage(error),
      });
    }
  }
  let integrity: ReactNode;
  if (check.state === "running") integrity = <span className="badge tone-neutral">Checking…</span>;
  else if (check.state === "done" && check.result) {
    integrity = check.result.intact
      ? <span className="badge tone-success"><ShieldCheck size={13} />Intact · checked just now</span>
      : <span className="badge tone-danger">CHANGED – the stored file no longer matches its SHA-256. Report this to your supervisor.</span>;
  } else if (check.state === "error") integrity = <span className="badge tone-warning">{check.message}</span>;
  else if (lastCheck) {
    integrity = lastCheck.event_type === "integrity_verified"
      ? <span className="badge tone-success"><ShieldCheck size={13} />Intact · last checked {formatDateTime(lastCheck.occurred_at)}</span>
      : <span className="badge tone-danger">CHANGED at the last check ({formatDateTime(lastCheck.occurred_at)}). Report this to your supervisor.</span>;
  } else integrity = <span className="badge tone-neutral">Not checked yet</span>;
  const rows = file.total_rows || file.accepted_rows + file.rejected_rows + file.duplicate_rows;
  let custodyBadge: ReactNode;
  if (custody.loading) custodyBadge = <span className="badge tone-neutral">Checking…</span>;
  else if (custody.error || !custody.data) custodyBadge = <span className="badge tone-warning">Not available</span>;
  else if (custody.data.chain_valid) {
    custodyBadge = <span className="badge tone-success"><ShieldCheck size={13} />Verified · {custody.data.events.length} events</span>;
  } else custodyBadge = <span className="badge tone-danger">Chain broken – report to supervisor</span>;
  return (
    <div className="evidence" data-testid="evidence-panel">
      <div className="evidence-head">
        <h3><FileCheck2 size={16} />{file.original_filename}</h3>
        <StatusBadge status={file.status} />
      </div>
      <dl className="kv">
        <dt>Source filename</dt><dd>{file.original_filename}</dd>
        <dt>File size</dt><dd>{formatBytes(file.size_bytes)}</dd>
        <dt>SHA-256</dt>
        <dd>
          <span className="hash">{file.sha256}</span>
          <button className="btn btn-sm" style={{ marginTop: 6 }} onClick={() => {
            navigator.clipboard?.writeText(file.sha256).then(() => { setCopied(true); setTimeout(() => setCopied(false), 1500); }, () => undefined);
          }}><Copy size={13} />{copied ? "Copied" : "Copy hash"}</button>
        </dd>
        <dt>Row count</dt><dd>{formatNumber(rows)} ({formatNumber(file.accepted_rows)} accepted · {formatNumber(file.rejected_rows)} rejected · {formatNumber(file.duplicate_rows)} duplicates)</dd>
        <dt>Import status</dt><dd><StatusBadge status={file.status} /></dd>
        <dt>Chain of custody</dt><dd>{custodyBadge}</dd>
        <dt>Integrity</dt>
        <dd>
          {integrity}{" "}
          <button className="btn btn-sm" type="button" onClick={() => void runCheck()}
                  disabled={IS_DEMO_DATA || check.state === "running"}
                  title={IS_DEMO_DATA ? "Available with a configured backend"
                    : "Re-read the stored original and compare its SHA-256 with the value recorded on receipt"}>
            Verify integrity
          </button>
          {check.state === "done" && check.result && !check.result.intact && (
            <div className="help" data-testid="integrity-hashes">
              Recorded: <span className="hash">{check.result.expected_sha256}</span><br />
              Observed: <span className="hash">{check.result.observed_sha256}</span>
            </div>
          )}
        </dd>
        <dt>Received</dt><dd>{formatDateTime(file.received_at)}{file.received_by ? ` by ${file.received_by}` : ""}</dd>
      </dl>
    </div>
  );
}
