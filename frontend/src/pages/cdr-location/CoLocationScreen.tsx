/**
 * D3-06 Co-location: POST /cases/{case}/analysis/co-location.
 * Exactly 2 identifiers; `window_seconds` is REQUIRED and has no default (DR-18). No score and no confidence is calculated.
 * Everything drawn (shared-site map, overlap timeline, shared-tower summary) is derived from the occasions the API returned.
 */
import { useMemo, useState } from "react";

import { ANALYSIS_TIMEOUT_MS, type FetchLike } from "../../api/cdr-location/client";
import { casePrefix } from "../../api/cdr-location/request";
import { useApiCall } from "../../api/cdr-location/useApiCall";
import { CallStatus, EmptyState, FormProblem } from "../../components/cdr-location/ApiStatus";
import { OverlapTimeline, SiteScatter, type ScatterSite } from "../../components/cdr-location/AnalysisParts";
import { useActiveNumbers } from "../../components/cdr-location/activeNumbers";
import { asArray, coords, duration, eventTime, ruleLabel, shortRef, text } from "../../components/cdr-location/format";
import { EntityFields, PeriodFields, SafeForm, entityBody, entityProblem, newEntity, periodBody, recentPeriod, type EntityDraft, type PeriodDraft } from "../../components/cdr-location/forms";
import { IndicatorDisclaimer, PartialNotice, ServerNotices, ServingTowerNotice, ThresholdsPendingNotice } from "../../components/cdr-location/Notices";
import { NumberFormatHint } from "../../components/cdr-location/NumberFormatHint";
import { towerLabel } from "../../components/cdr-location/towerKey";
import { Generated, Limitations, ScreenFrame } from "./common";

type Side = { record_id?: string; time?: string; tower_version_id?: string };
type Occasion = {
  key?: string;
  match?: string;
  site?: { latitude?: number; longitude?: number; site_name?: string | null };
  a?: Side;
  b?: Side;
  delta_seconds?: number;
};
type CoData = {
  occasions?: Occasion[];
  records_considered?: number;
  partial?: boolean;
  parameters?: { window_seconds?: number; match?: string };
  rule_version?: string;
  limitations?: string[];
};

export function windowProblem(value: string): string | null {
  if (value.trim() === "") return "Enter the time window in seconds (required; there is no default).";
  const n = Number(value);
  if (!Number.isInteger(n) || n < 1 || n > 86_400) return "The time window must be a whole number of seconds from 1 to 86400.";
  return null;
}

export type SharedTower = { key: string; name: string; cell?: string; latitude?: number; longitude?: number; occasions: number; first: string; last: string; minDelta: number | null; maxDelta: number | null };

/** Group the returned occasions by their site/cell key (no value is added). */
export function sharedTowers(occasions: Occasion[]): SharedTower[] {
  const map = new Map<string, SharedTower>();
  for (const o of occasions) {
    const key = String(o.key ?? `${o.site?.latitude},${o.site?.longitude}`);
    const times = [o.a?.time, o.b?.time].filter((t): t is string => typeof t === "string").sort();
    const cur = map.get(key) ?? {
      key, name: String(o.site?.site_name ?? "site"), cell: o.match === "cell" ? (towerLabel(o.key) ?? String(o.key ?? "")) : undefined, latitude: o.site?.latitude, longitude: o.site?.longitude,
      occasions: 0, first: times[0] ?? "", last: times[times.length - 1] ?? "", minDelta: null, maxDelta: null,
    };
    cur.occasions += 1;
    if (times[0] && (!cur.first || times[0] < cur.first)) cur.first = times[0];
    if (times.length && times[times.length - 1] > cur.last) cur.last = times[times.length - 1];
    if (typeof o.delta_seconds === "number") {
      cur.minDelta = cur.minDelta === null ? o.delta_seconds : Math.min(cur.minDelta, o.delta_seconds);
      cur.maxDelta = cur.maxDelta === null ? o.delta_seconds : Math.max(cur.maxDelta, o.delta_seconds);
    }
    map.set(key, cur);
  }
  return [...map.values()];
}

const MATCH_LABEL = { site: "site – every cell at one location", cell: "cell – the exact same cell" } as const;
/** Quick choices for the time window. None is preselected: the window is the analyst's own decision (DR-18). */
const WINDOWS: Array<[string, number]> = [["1 minute", 60], ["5 minutes", 300], ["15 minutes", 900], ["30 minutes", 1800], ["1 hour", 3600]];

export function CoLocationScreen({ caseId, fetchImpl }: { caseId: string; fetchImpl?: FetchLike }) {
  const call = useApiCall<CoData>(fetchImpl, ANALYSIS_TIMEOUT_MS);
  const [entities, setEntities] = useState<EntityDraft[]>([newEntity(), newEntity()]);
  const [period, setPeriod] = useState<PeriodDraft>(() => recentPeriod(365)); // the last 12 months until changed
  const active = useActiveNumbers(caseId);
  const [windowSeconds, setWindowSeconds] = useState("");
  const [match, setMatch] = useState<"cell" | "site">("site");
  const [problem, setProblem] = useState<string | null>(null);

  const submit = () => {
    const p = periodBody(period);
    let problemText = !p.ok ? p.problem : entityProblem(entities, 2, 2);
    if (!problemText) problemText = windowProblem(windowSeconds);
    setProblem(problemText);
    if (!p.ok || problemText) return;
    void call.run({
      method: "POST",
      path: `${casePrefix(caseId)}/analysis/co-location`,
      body: {
        time_from: p.time_from,
        time_to: p.time_to,
        entities: entityBody(entities),
        window_seconds: Number(windowSeconds),
        match,
      },
    });
  };

  const data = call.state.status === "success" ? call.state.envelope.data : null;
  const occasions = asArray<Occasion>(data?.occasions);
  const towers = useMemo(() => sharedTowers(occasions), [occasions]);
  const scatter: ScatterSite[] = towers
    .filter((t) => typeof t.latitude === "number" && typeof t.longitude === "number")
    .map((t) => ({ id: t.key, latitude: t.latitude as number, longitude: t.longitude as number, label: t.name, count: t.occasions }));
  const overlap = occasions
    .filter((o) => typeof o.a?.time === "string" && typeof o.b?.time === "string")
    .map((o, i) => ({ key: `${o.key ?? i}-${i}`, a: o.a?.time as string, b: o.b?.time as string, delta: o.delta_seconds }));
  const considered = data?.records_considered;

  return (
    <ScreenFrame view="co-location" caseId={caseId} title="Co-location">
      <section className="panel" aria-label="Co-location filters">
        <SafeForm label="Co-location query" onSubmit={submit}>
          <EntityFields entities={entities} onChange={setEntities} min={2} max={2} legend="Number or device A and B" suggestions={active} />
          <PeriodFields period={period} onChange={setPeriod} />
          <fieldset>
            <legend>How close in time</legend>
            <p className="hint">Two records count as together when they are at the same place within this time of each other.</p>
            <div className="chip-group" role="group" aria-label="Quick choices for the time window">
              {WINDOWS.map(([label, seconds]) => (
                <button key={seconds} type="button" className="chip-button" aria-pressed={windowSeconds === String(seconds)} onClick={() => setWindowSeconds(String(seconds))}>
                  {label}
                </button>
              ))}
            </div>
            <label>
              Time window in seconds (required)
              <input
                type="number"
                min={1}
                max={86400}
                required
                placeholder="pick one above or type seconds"
                value={windowSeconds}
                onChange={(e) => setWindowSeconds(e.target.value)}
              />
            </label>
          </fieldset>
          <fieldset>
            <legend>Match by</legend>
            {(["site", "cell"] as const).map((m) => (
              <label key={m} className="inline">
                <input type="radio" name="co-match" checked={match === m} onChange={() => setMatch(m)} /> {MATCH_LABEL[m]}
              </label>
            ))}
          </fieldset>
          <FormProblem problem={problem} />
          <div className="form-actions">
            <button type="submit">Find co-location occasions</button>
          </div>
        </SafeForm>
      </section>
      <CallStatus state={call.state} />
      {call.state.status === "success" && data && (
        <>
          {/* the notices that qualify an indicator result are shown with the result, not above the form */}
          <div className="result-meta">
            <IndicatorDisclaimer />
            <ServingTowerNotice />
            <ServerNotices meta={{ disclaimer: call.state.envelope.meta?.disclaimer }} />
            <Generated meta={call.state.envelope.meta} />
          </div>
          <PartialNotice partial={data.partial} />
          <p className="summary-line" data-section="co-summary">
            <strong>{occasions.length}</strong> occasion{occasions.length === 1 ? "" : "s"} · <strong>{towers.length}</strong> shared tower{towers.length === 1 ? "" : "s"} ·{" "}
            <strong>{text(considered)}</strong> records compared · window {duration(data.parameters?.window_seconds)} · match {text(data.parameters?.match)}
            <span className="sub"> · rule version {ruleLabel(data.rule_version)}</span>
          </p>
          <details className="limits" data-section="limits-fold">
            <summary>Limitations</summary>
            <ThresholdsPendingNotice />
            <Limitations items={data.limitations} />
          </details>
          {occasions.length === 0 ? (
            <>
              <EmptyState>No co-location occasions within the chosen window.</EmptyState>
              <NumberFormatHint entities={entities} />
              <details className="limits" open={considered === 0}>
                <summary>What this result means</summary>
                <section className="empty-detail" data-section="no-result">
                <ul>
                  <li>
                    {considered === 0
                      ? "There were no located records to compare for these two subjects in this period."
                      : `${text(considered)} located records were compared and none of them matched within the window.`}
                  </li>
                  <li>It does not show that the two subjects were apart: only records with a located serving tower can be compared.</li>
                  <li>A wider time window or the other matching level may be tried; nothing is assumed in the meantime.</li>
                </ul>
                </section>
              </details>
            </>
          ) : (
            <>
              <div className="viz-grid">
                <section className="panel" aria-label="Shared tower map">
                  <h3>Shared tower map</h3>
                  <SiteScatter sites={scatter} caption="Sites where both subjects were recorded within the window" />
                </section>
                <section className="panel" aria-label="Overlap timeline">
                  <h3>Overlap timeline</h3>
                  <OverlapTimeline rows={overlap} labels={["Subject A", "Subject B"]} />
                </section>
              </div>
              <section className="panel" aria-label="Common towers">
                <h3>Common towers</h3>
                <div className="table-scroll">
                  <table className="data-table">
                    <caption>Towers or sites shared by both subjects (from the occasions below)</caption>
                    <thead>
                      <tr>
                        <th>Tower / site</th>
                        <th>Position (approximate)</th>
                        <th>Occasions</th>
                        <th>First record</th>
                        <th>Last record</th>
                        <th>Smallest / largest gap (s)</th>
                      </tr>
                    </thead>
                    <tbody>
                      {towers.map((t) => (
                        <tr key={t.key}>
                          <td>
                            {t.name}
                            {t.cell && <div className="sub">{t.cell}</div>}
                          </td>
                          <td>{coords(t.latitude, t.longitude)}</td>
                          <td>{t.occasions}</td>
                          <td>{t.first || "–"}</td>
                          <td>{t.last || "–"}</td>
                          <td>{t.minDelta === null ? "–" : `${t.minDelta} / ${t.maxDelta}`}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              </section>
              <section className="panel" aria-label="Occasions">
                <div className="table-scroll">
                  <table className="data-table">
                    <caption>Occasions (indicators, not proof; no score)</caption>
                    <thead>
                      <tr>
                        <th>Site / cell</th>
                        <th>A record</th>
                        <th>A time</th>
                        <th>B record</th>
                        <th>B time</th>
                        <th>Δt</th>
                      </tr>
                    </thead>
                    <tbody>
                      {occasions.map((o, i) => (
                        <tr key={i}>
                          <td>
                            {text(o.site?.site_name)} <span className="sub">{coords(o.site?.latitude, o.site?.longitude)}</span>
                            <div className="sub">
                              <code>{text(o.key)}</code>
                            </div>
                          </td>
                          <td>
                            <code title={text(o.a?.record_id)}>{shortRef(o.a?.record_id)}</code>
                          </td>
                          <td>{eventTime(o.a?.time)}</td>
                          <td>
                            <code title={text(o.b?.record_id)}>{shortRef(o.b?.record_id)}</code>
                          </td>
                          <td>{eventTime(o.b?.time)}</td>
                          <td>{duration(o.delta_seconds)}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
                <p className="hint" data-section="strength">
                  Strength of each occasion is not rated: the API assigns no score and no confidence level (thresholds are pending).
                  Each occasion lists the supporting record of both subjects.
                </p>
              </section>
            </>
          )}
        </>
      )}
    </ScreenFrame>
  );
}
