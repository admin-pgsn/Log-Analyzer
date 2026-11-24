/**
 * D3-08 Location anomalies: POST /cases/{case}/analysis/anomalies.
 * Data-quality findings DQ-01 … DQ-06 and, when the analyst supplies the thresholds, movement indicators
 * LA-01 (impossible travel), LA-02 (rapid tower change) and LA-03 (possible cloning / concurrent use).
 * A limit the analyst leaves empty takes a proposed default (DR-18 has no approved value); the result lists the defaults used.
 * No severity or confidence is shown (none is approved).
 */
import { useState } from "react";

import { ANALYSIS_TIMEOUT_MS, type FetchLike } from "../../api/cdr-location/client";
import { casePrefix } from "../../api/cdr-location/request";
import { useApiCall } from "../../api/cdr-location/useApiCall";
import { CallStatus, EmptyState, FormProblem } from "../../components/cdr-location/ApiStatus";
import { useActiveNumbers } from "../../components/cdr-location/activeNumbers";
import { asArray, asRecord, duration, eventTime, ruleLabel, shortRef, text } from "../../components/cdr-location/format";
import { EntityFields, PeriodFields, SafeForm, entityBody, entityProblem, periodBody, recentPeriod, type EntityDraft, type PeriodDraft } from "../../components/cdr-location/forms";
import { IndicatorDisclaimer, PartialNotice, ServerNotices, ThresholdsPendingNotice, plainNotice } from "../../components/cdr-location/Notices";
import { Generated, RecordIds, ScreenFrame } from "./common";

type Finding = {
  rule_id: string;
  rule_version?: string;
  category?: string;
  description?: string;
  count?: number;
  record_ids?: string[];
  explanation?: string;
  instances?: Instance[];
  instances_truncated?: boolean;
};
type Site = { site_name?: string | null; time?: string; record_id?: string };
type Instance = {
  entity_index?: number;
  from?: Site;
  to?: Site;
  distance_km?: number;
  delta_seconds?: number;
  implied_speed_kmh?: number;
  record_ids?: string[];
};
type AnomalyData = {
  findings?: Finding[];
  rules_evaluated?: Record<string, string>;
  rules_pending?: Record<string, string>;
  records_considered?: number;
  partial?: boolean;
  notice?: string;
  movement_parameters?: Record<string, number>;
  movement_defaults_used?: Record<string, number>;
  movement_limitations?: string[];
};

type MovementDraft = { speed: string; distance: string; rapid: string; concurrent: string };

/** Plain labels of the four movement limits (also used in the validation messages). */
export const LABEL = {
  speed: "Impossible travel – faster than (km/h)",
  distance: "Only count moves farther than (km)",
  rapid: "Rapid tower change – within (seconds)",
  concurrent: "Same number in two places – within (seconds)",
} as const;

/** Shown inside the empty boxes: the server's proposed defaults (it reports the values it really used with each result). */
const DEFAULT_HINT = { speed: "900 (default)", distance: "50 (default)", rapid: "60 (default)", concurrent: "60 (default)" } as const;
const UNIT: Record<string, string> = { max_speed_kmh: "km/h", min_distance_km: "km", rapid_change_window_seconds: "s", concurrent_window_seconds: "s" };

/** The checks in words (the API sends only a code). Data-quality checks are named by their own description. */
const RULE_NAME: Record<string, string> = {
  "LA-01": "Impossible travel",
  "LA-02": "Rapid tower change",
  "LA-03": "Same number in two places at once",
};
export function ruleName(id: string, description?: string): string {
  return RULE_NAME[id] ?? (description ? description.replace(/\s*\([^)]*\)\s*$/, "") : id);
}
const categoryWord = (c?: string) => (!c || c === "data_quality" ? "Data quality" : c === "movement" ? "Movement" : c.replace(/_/g, " "));
const NO_MOVEMENT: MovementDraft = { speed: "", distance: "", rapid: "", concurrent: "" };

function numberProblem(label: string, value: string, min: number, max: number, whole: boolean): string | null {
  if (value.trim() === "") return null;
  const n = Number(value);
  if (!Number.isFinite(n) || n < min || n > max || (whole && !Number.isInteger(n))) {
    return `${label} must be ${whole ? "a whole number" : "a number"} from ${min} to ${max}.`;
  }
  return null;
}

/** Returns the first problem with the optional movement thresholds, or null. */
export function movementProblem(m: MovementDraft): string | null {
  return (
    numberProblem(LABEL.speed, m.speed, 0.1, 3000, false) ||
    numberProblem(LABEL.distance, m.distance, 0, 20000, false) ||
    numberProblem(LABEL.rapid, m.rapid, 1, 86400, true) ||
    numberProblem(LABEL.concurrent, m.concurrent, 0, 86400, true)
  );
}

/** Only the thresholds the analyst typed; an empty field is not sent, so the rule stays pending. */
export function movementBody(m: MovementDraft): Record<string, number> {
  const out: Record<string, number> = {};
  if (m.speed.trim() !== "") out.max_speed_kmh = Number(m.speed);
  if (m.distance.trim() !== "") out.min_distance_km = Number(m.distance);
  if (m.rapid.trim() !== "") out.rapid_change_window_seconds = Number(m.rapid);
  if (m.concurrent.trim() !== "") out.concurrent_window_seconds = Number(m.concurrent);
  return out;
}

function InstanceTable({ finding }: { finding: Finding }) {
  const rows = asArray<Instance>(finding.instances);
  if (!rows.length) return null;
  return (
    <div className="table-scroll" data-section={`instances-${finding.rule_id}`}>
      <table className="data-table">
        <caption>{ruleName(finding.rule_id, finding.description)}: the cases found{finding.instances_truncated ? " (the first ones only)" : ""}</caption>
        <thead>
          <tr><th>Number or device</th><th>From</th><th>To</th><th>Distance</th><th>Time apart</th><th>Implied speed</th><th>Records</th></tr>
        </thead>
        <tbody>
          {rows.map((r, i) => (
            <tr key={`${finding.rule_id}-${i}`}>
              <td>{typeof r.entity_index === "number" ? `#${r.entity_index + 1}` : "–"}</td>
              <td>{text(r.from?.site_name)} <span className="muted">{eventTime(r.from?.time)}</span></td>
              <td>{text(r.to?.site_name)} <span className="muted">{eventTime(r.to?.time)}</span></td>
              <td>{typeof r.distance_km === "number" ? `${r.distance_km} km` : "–"}</td>
              <td>{duration(r.delta_seconds)}</td>
              <td>{r.implied_speed_kmh === undefined ? "–" : `${text(r.implied_speed_kmh)} km/h`}</td>
              <td><RecordIds ids={(r.record_ids ?? []).map((id) => shortRef(id))} /></td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function RuleList({ caption, rules, pending }: { caption: string; rules: unknown; pending?: boolean }) {
  const entries = Object.entries(asRecord(rules)).filter((e): e is [string, string] => typeof e[1] === "string");
  if (!entries.length) return null;
  return (
    <section className={pending ? "rules rules-pending" : "rules"} data-section={pending ? "rules-pending" : "rules-evaluated"}>
      <h4>{caption}</h4>
      <ul>
        {entries.map(([id, description]) => (
          <li key={id}>
            <strong>{ruleName(id, description)}</strong> – {plainNotice(description)}
          </li>
        ))}
      </ul>
    </section>
  );
}

export function AnomaliesScreen({ caseId, fetchImpl }: { caseId: string; fetchImpl?: FetchLike }) {
  const call = useApiCall<AnomalyData>(fetchImpl, ANALYSIS_TIMEOUT_MS);
  const [entities, setEntities] = useState<EntityDraft[]>([]);
  const [period, setPeriod] = useState<PeriodDraft>(() => recentPeriod(365)); // the last 12 months until changed
  const [problem, setProblem] = useState<string | null>(null);
  const [move, setMove] = useState<MovementDraft>(NO_MOVEMENT);
  const active = useActiveNumbers(caseId);

  const submit = () => {
    const p = periodBody(period);
    const problemText = !p.ok ? p.problem : entityProblem(entities, 0, 10) || movementProblem(move);
    setProblem(problemText);
    if (!p.ok || problemText) return;
    void call.run({
      method: "POST",
      path: `${casePrefix(caseId)}/analysis/anomalies`,
      body: { time_from: p.time_from, time_to: p.time_to, entities: entityBody(entities), ...movementBody(move) },
    });
  };

  const data = call.state.status === "success" ? call.state.envelope.data : null;
  const findings = asArray<Finding>(data?.findings);

  return (
    <ScreenFrame view="anomalies" caseId={caseId} title="Location anomalies">
      <section className="panel" aria-label="Anomaly filters">
      <SafeForm label="Anomaly query" onSubmit={submit}>
        <PeriodFields period={period} onChange={setPeriod} />
        <EntityFields
          entities={entities}
          onChange={setEntities}
          min={0}
          max={10}
          legend="Number or device"
          note="Needed only for the movement checks."
          suggestions={active}
        />
        <details className="more-filters" data-section="movement-fields">
          <summary>Movement checks (optional)</summary>
          <p className="hint">Leave a box empty to use the default shown in it, or type your own limit. Defaults are proposed values, not an approved standard.</p>
          <label>{LABEL.speed}
            <input inputMode="decimal" placeholder={DEFAULT_HINT.speed} value={move.speed} onChange={(e) => setMove({ ...move, speed: e.target.value })} />
          </label>
          <label>{LABEL.distance}
            <input inputMode="decimal" placeholder={DEFAULT_HINT.distance} value={move.distance} onChange={(e) => setMove({ ...move, distance: e.target.value })} />
          </label>
          <label>{LABEL.rapid}
            <input inputMode="numeric" placeholder={DEFAULT_HINT.rapid} value={move.rapid} onChange={(e) => setMove({ ...move, rapid: e.target.value })} />
          </label>
          <label>{LABEL.concurrent}
            <input inputMode="numeric" placeholder={DEFAULT_HINT.concurrent} value={move.concurrent} onChange={(e) => setMove({ ...move, concurrent: e.target.value })} />
          </label>
          <p className="hint">Impossible travel uses the speed and the distance. Rapid tower change uses its window. Same number in two places uses its window and the distance.</p>
        </details>
        <FormProblem problem={problem} />
        <div className="form-actions">
          <button type="submit">Run anomaly checks</button>
        </div>
      </SafeForm>
      </section>
      <CallStatus state={call.state} />
      {call.state.status === "success" && data && (
        <>
          {/* the notices that qualify an indicator result are shown with the result, not above the form */}
          <IndicatorDisclaimer />
          <ServerNotices meta={{ disclaimer: call.state.envelope.meta?.disclaimer }} />
          <Generated meta={call.state.envelope.meta} />
          {data.notice && <p className="notice">Notice: {plainNotice(data.notice)}</p>}
          <PartialNotice partial={data.partial} />
          <p className="summary-line" data-section="anomaly-summary">
            <strong>{findings.length}</strong> finding{findings.length === 1 ? "" : "s"} · <strong>{text(data.records_considered)}</strong> records checked ·{" "}
            {Object.keys(asRecord(data.rules_evaluated)).length} rule{Object.keys(asRecord(data.rules_evaluated)).length === 1 ? "" : "s"} ran
            {Object.keys(asRecord(data.rules_pending)).length > 0 && ` · ${Object.keys(asRecord(data.rules_pending)).length} movement check${Object.keys(asRecord(data.rules_pending)).length === 1 ? "" : "s"} not run (no limits entered)`}
          </p>
          {findings.length === 0 ? (
            <>
              <EmptyState>No data-quality findings for this period.</EmptyState>
              <p className="hint" data-section="no-anomaly">
                {text(data.records_considered)} record(s) were checked and none raised an indicator. This is not a statement that the data are perfect:
                only the checks listed under “How this was checked” ran.
              </p>
            </>
          ) : (
            findings.map((f) => (
              <article key={f.rule_id} className="finding" data-rule={f.rule_id}>
                <div className="finding-head">
                  <strong>{ruleName(f.rule_id, f.description)}</strong>
                  <span className="chip">{categoryWord(f.category)}</span>
                </div>
                <p>{text(f.explanation ?? f.description)}</p>
                <dl>
                  <dt>Records</dt>
                  <dd>
                    {text(f.count)} record{f.count === 1 ? "" : "s"}
                    <details className="why">
                      <summary>Show the record ids{(f.record_ids ?? []).length >= 20 ? " (first 20)" : ""}</summary>
                      <RecordIds ids={f.record_ids} />
                    </details>
                  </dd>
                </dl>
                <details className="why">
                  <summary>Why was this raised?</summary>
                  <dl>
                    <dt>Check</dt><dd>{f.rule_id} · version {ruleLabel(f.rule_version)}</dd>
                    <dt>Category</dt><dd>{categoryWord(f.category)}</dd>
                    <dt>What it looks for</dt><dd>{text(f.description)}</dd>
                  </dl>
                </details>
                <InstanceTable finding={f} />
              </article>
            ))
          )}
          {Object.keys(asRecord(data.movement_defaults_used)).length > 0 && (
            <p className="notice" data-notice="movement-defaults-used">
              Default limits used for the movement checks (you left these empty):{" "}
              {Object.entries(asRecord(data.movement_defaults_used)).map(([k, v]) => `${text(v)} ${UNIT[k] ?? ""}`.trim() + ` (${k.replace(/_/g, " ")})`).join("; ")}.
              They are proposed values, not an approved standard.
            </p>
          )}
          {asArray<string>(data.movement_limitations).length > 0 && Object.keys(asRecord(data.movement_parameters)).length > 0 && (
            <section className="panel" data-section="movement-limitations">
              <h4>Limits of the movement checks</h4>
              <ul>{asArray<string>(data.movement_limitations).map((l) => <li key={l}>{l}</li>)}</ul>
            </section>
          )}
          <details className="limits" data-section="how-checked">
            <summary>How this was checked</summary>
            <ThresholdsPendingNotice />
            <RuleList caption="Checks that ran" rules={data.rules_evaluated} />
            <RuleList caption="Movement checks not run" rules={data.rules_pending} pending />
          </details>
        </>
      )}
    </ScreenFrame>
  );
}
