import { AlertTriangle, CheckCircle2, XCircle } from "lucide-react";
import { type ReactNode, useState } from "react";

import { type IssueGroup, type Readiness, type ReadinessActionId, groupIssues } from "../../lib/cdr-import/importReadiness";

export interface StatusCount { label: string; value: ReactNode }

/** The single status of the mapping page: ready / ready with warnings / cannot import, the reasons, the actions and the counts. */
export function ImportStatusBar({ readiness, counts = [], dimmed, onAction, label = "Import status" }: {
  readiness: Readiness;
  label?: string;
  counts?: StatusCount[];
  dimmed?: boolean;
  onAction?: (id: ReadinessActionId) => void;
}) {
  const Icon = readiness.level === "ready" ? CheckCircle2 : readiness.level === "warning" ? AlertTriangle : XCircle;
  return (
    <section className={`status-bar status-${readiness.level}`} role="status" aria-label={label}>
      <div className="status-main">
        <Icon size={20} aria-hidden className="status-icon" />
        <div className="status-text">
          <strong>{readiness.title}</strong>
          {readiness.reasons.length > 0 && (
            <ul className="status-reasons">
              {readiness.reasons.map((reason) => (
                <li key={reason.short + reason.text}>
                  <span>{reason.text}</span>
                  {reason.action && (
                    <button type="button" className="btn btn-sm btn-primary" onClick={() => onAction?.(reason.action!.id)}>
                      {reason.action.label}
                    </button>
                  )}
                </li>
              ))}
            </ul>
          )}
        </div>
      </div>
      {counts.length > 0 && (
        <dl className="status-counts" style={dimmed ? { opacity: 0.45 } : undefined} aria-label="Counts">
          {counts.map((c) => (
            <div key={c.label}><dt>{c.label}</dt><dd>{c.value}</dd></div>
          ))}
        </dl>
      )}
    </section>
  );
}

type Filter = "all" | "error" | "warning";

interface IssueLike { row: number | null; field: string | null; column: string | null; value: string | null; code: string; reason: string; severity: "error" | "warning" }

/** Validation issues grouped by rule with a severity filter; each group lists its first examples. */
export function GroupedIssues({ issues }: { issues: IssueLike[] }) {
  const [filter, setFilter] = useState<Filter>("all");
  const groups = groupIssues(issues);
  const errors = issues.filter((i) => i.severity === "error").length;
  const warnings = issues.length - errors;
  const shown = groups.filter((g) => filter === "all" || g.severity === filter);
  const options: Array<[Filter, string, number]> = [["all", "All", issues.length], ["error", "Errors", errors], ["warning", "Warnings", warnings]];
  return (
    <div className="issue-groups">
      <div className="issue-filter" role="group" aria-label="Show">
        {options.map(([id, label, n]) => (
          <button key={id} type="button" className={`chip${filter === id ? " active" : ""}`} aria-pressed={filter === id}
                  onClick={() => setFilter(id)}>
            {label} <span className="chip-count">{n}</span>
          </button>
        ))}
      </div>
      <ul className="issue-list">
        {shown.map((g) => <IssueGroupItem key={g.key} group={g as IssueGroup<IssueLike>} />)}
      </ul>
    </div>
  );
}

function IssueGroupItem({ group }: { group: IssueGroup<IssueLike> }) {
  return (
    <li className={`issue-group ${group.severity === "error" ? "issue-error" : "issue-warning"}`}>
      <div className="issue-head">
        <strong>{group.field ?? "File"}</strong>
        <span className="badge tone-neutral">{group.code}</span>
        <span className="issue-count">{group.count} {group.count === 1 ? "row" : "rows"}</span>
      </div>
      <div className="issue-reason">{group.reason}</div>
      <details>
        <summary>Show examples</summary>
        <ul className="issue-samples">
          {group.samples.map((s, index) => (
            <li key={`${s.row}-${index}`}>
              {s.row ? `Row ${s.row}` : "File"}{s.field ? ` · ${s.field}` : ""}
              {s.value ? <>: <code>{s.value}</code></> : null}
            </li>
          ))}
        </ul>
      </details>
    </li>
  );
}
