/**
 * D3-09 Investigation summary: POST /cases/{case}/summary.
 * Observed facts, derived indicators, system warnings and data limitations are shown in separate,
 * labelled sections. Read-only: the summary is the base of the reports.
 */
import { useState } from "react";

import { ANALYSIS_TIMEOUT_MS, type FetchLike } from "../../api/cdr-location/client";
import { casePrefix } from "../../api/cdr-location/request";
import { useApiCall } from "../../api/cdr-location/useApiCall";
import { CallStatus, EmptyState, FormProblem } from "../../components/cdr-location/ApiStatus";
import { asArray, asRecord, counts, text } from "../../components/cdr-location/format";
import { EntityFields, PeriodFields, SafeForm, entityBody, entityLabel, entityProblem, newEntity, periodBody, type EntityDraft, type PeriodDraft } from "../../components/cdr-location/forms";
import { IndicatorDisclaimer, plainNotice, ServerNotices, ServingTowerNotice } from "../../components/cdr-location/Notices";
import { CountTable, Generated, RecordIds, ScreenFrame } from "./common";

type TopSite = { site_key?: string; event_count?: number; site_name?: string | null; record_ids?: string[] };
type PerEntity = {
  entity_index: number;
  records?: number;
  located_for_entity?: number;
  first_located?: string | null;
  last_located?: string | null;
  top_sites?: TopSite[];
};
type SummaryData = {
  period?: { from?: string; to?: string };
  observed?: Record<string, unknown>;
  derived?: Record<string, unknown>;
  system_warnings?: string[];
  rule_versions?: Record<string, string>;
  data_limitations?: string[];
};

function DerivedPart({ label, value, render }: { label: string; value: unknown; render: (items: unknown[]) => string }) {
  if (value === undefined) return null;
  return (
    <div className="derived-part">
      <h5>{label}</h5>
      {value === "not_permitted" ? (
        <p className="sub">Not permitted for this session (the server decided).</p>
      ) : Array.isArray(value) ? (
        <p>{value.length ? render(value) : "None."}</p>
      ) : (
        <p>–</p>
      )}
    </div>
  );
}

export function SummaryScreen({ caseId, fetchImpl }: { caseId: string; fetchImpl?: FetchLike }) {
  const call = useApiCall<SummaryData>(fetchImpl, ANALYSIS_TIMEOUT_MS);
  const [entities, setEntities] = useState<EntityDraft[]>([newEntity()]);
  const [period, setPeriod] = useState<PeriodDraft>({ from: "", to: "" });
  const [windowSeconds, setWindowSeconds] = useState("");
  const [problem, setProblem] = useState<string | null>(null);
  const [kinds, setKinds] = useState<Array<{ kind: string }>>([]);

  const submit = () => {
    const p = periodBody(period);
    let problemText = !p.ok ? p.problem : entityProblem(entities, 1, 10);
    const n = Number(windowSeconds);
    if (!problemText && windowSeconds.trim() !== "" && !(Number.isInteger(n) && n >= 1 && n <= 86_400)) {
      problemText = "The optional co-location window must be 1–86400 seconds.";
    }
    setProblem(problemText);
    if (!p.ok || problemText) return;
    setKinds(entities.map((e) => ({ kind: e.kind })));
    const body = {
      time_from: p.time_from,
      time_to: p.time_to,
      entities: entityBody(entities),
      ...(windowSeconds.trim() !== "" ? { window_seconds: n } : {}),
    };
    void call.run({ method: "POST", path: `${casePrefix(caseId)}/summary`, body });
  };

  const data = call.state.status === "success" ? call.state.envelope.data : null;
  const observed = asRecord(data?.observed);
  const derived = asRecord(data?.derived);

  return (
    <ScreenFrame view="summary" caseId={caseId}>
      <ServingTowerNotice />
      <IndicatorDisclaimer />
      <SafeForm label="Summary query" onSubmit={submit}>
        <EntityFields entities={entities} onChange={setEntities} min={1} max={10} />
        <PeriodFields period={period} onChange={setPeriod} />
        <label>
          Co-location window in seconds (optional; no default)
          <input type="number" min={1} max={86400} value={windowSeconds} onChange={(e) => setWindowSeconds(e.target.value)} />
        </label>
        <FormProblem problem={problem} />
        <button type="submit">Build summary</button>
      </SafeForm>
      <CallStatus state={call.state} />
      {call.state.status === "success" && data && (
        <div className="summary">
          <ServerNotices meta={call.state.envelope.meta} />
          <Generated meta={call.state.envelope.meta} />
          <p>
            Period {text(data.period?.from)} – {text(data.period?.to)}
          </p>
          {observed.records === 0 && <EmptyState>No records for these identifiers in this period.</EmptyState>}
          <section className="summary-section summary-observed" data-section="observed">
            <h3>Observed (facts from the records)</h3>
            <dl className="facts">
              <dt>Records</dt>
              <dd>{text(observed.records)}</dd>
              <dt>First event</dt>
              <dd>{text(observed.first_event)}</dd>
              <dt>Last event</dt>
              <dd>{text(observed.last_event)}</dd>
              <dt>Towers seen</dt>
              <dd>{text(observed.towers_seen)}</dd>
            </dl>
            {counts(observed.by_event_type).length > 0 && <CountTable caption="By event type" data={counts(observed.by_event_type)} />}
            {counts(observed.location_status).length > 0 && <CountTable caption="Location status" data={counts(observed.location_status)} />}
          </section>
          <section className="summary-section summary-derived" data-section="derived">
            <h3>Derived (indicators for analyst review – not conclusions)</h3>
            {asArray<PerEntity>(derived.per_entity).map((pe) => (
              <div key={pe.entity_index} className="derived-part">
                <h5>{entityLabel(pe.entity_index, kinds)}</h5>
                <p>
                  Records {text(pe.records)} · located {text(pe.located_for_entity)} · first {text(pe.first_located)} · last{" "}
                  {text(pe.last_located)}
                </p>
                {asArray<TopSite>(pe.top_sites).length > 0 && (
                  <table className="data-table compact">
                    <caption>Most frequent serving-tower sites (approximate)</caption>
                    <tbody>
                      {asArray<TopSite>(pe.top_sites).map((s, i) => (
                        <tr key={i}>
                          <th scope="row">{text(s.site_name)}</th>
                          <td>{text(s.event_count)} events</td>
                          <td>
                            <RecordIds ids={s.record_ids} />
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                )}
              </div>
            ))}
            <DerivedPart label="Common towers (site level)" value={derived.common_towers} render={(r) => `${r.length} shared site(s).`} />
            <DerivedPart label="Co-location occasions" value={derived.co_location} render={(r) => `${r.length} occasion(s) within the chosen window.`} />
            <DerivedPart
              label="Data-quality findings"
              value={derived.anomalies}
              render={(r) => r.map((f) => `${text(asRecord(f).rule_id)}: ${text(asRecord(f).count)}`).join(", ")}
            />
          </section>
          <section className="summary-section summary-warnings" data-section="system_warnings">
            <h3>System warnings</h3>
            <ul>
              {asArray<string>(data.system_warnings).map((w, i) => (
                <li key={i}>{text(w)}</li>
              ))}
            </ul>
          </section>
          <section className="summary-section summary-limitations" data-section="data_limitations">
            <h3>Data limitations</h3>
            <ul>
              {asArray<string>(data.data_limitations).map((l, i) => (
                <li key={i}>{typeof l === "string" ? plainNotice(l) : text(l)}</li>
              ))}
            </ul>
            <p className="sub">
              Rule versions:{" "}
              {Object.entries(asRecord(data.rule_versions))
                .map(([k, v]) => `${k} ${text(v)}`)
                .join(", ") || "–"}
            </p>
          </section>
        </div>
      )}
    </ScreenFrame>
  );
}
