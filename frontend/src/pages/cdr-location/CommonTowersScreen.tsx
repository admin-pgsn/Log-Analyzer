/** D3-05 Common tower analysis: POST /cases/{case}/analysis/common-towers (2–10 identifiers). */
import { useState } from "react";

import { ANALYSIS_TIMEOUT_MS, type FetchLike } from "../../api/cdr-location/client";
import { casePrefix } from "../../api/cdr-location/request";
import { useApiCall } from "../../api/cdr-location/useApiCall";
import { CallStatus, EmptyState, FormProblem } from "../../components/cdr-location/ApiStatus";
import { CorrelationGraph } from "../../components/cdr-location/CorrelationGraph";
import { NumberFormatHint } from "../../components/cdr-location/NumberFormatHint";
import { asArray, asRecord, coords, counts, ruleLabel, text } from "../../components/cdr-location/format";
import { useActiveNumbers } from "../../components/cdr-location/activeNumbers";
import { EntityFields, PeriodFields, SafeForm, entityBody, entityLabel, entityProblem, newEntity, periodBody, recentPeriod, type EntityDraft, type PeriodDraft } from "../../components/cdr-location/forms";
import { IndicatorDisclaimer, PartialNotice, ServerNotices, ServingTowerNotice } from "../../components/cdr-location/Notices";
import { CountTable, Generated, Limitations, RecordIds, ScreenFrame } from "./common";

type PerEntity = { entity_index: number; event_count?: number; first_seen?: string; last_seen?: string; record_ids?: string[] };
type CommonResult = {
  key: string;
  level?: string;
  tower?: Record<string, unknown> | null;
  site?: { latitude?: number; longitude?: number; site_name?: string | null };
  entity_count?: number;
  per_entity?: PerEntity[];
};
type CommonData = {
  results?: CommonResult[];
  excluded_events?: Record<string, number>;
  records_considered?: number;
  partial?: boolean;
  rule_version?: string;
  limitations?: string[];
};

export function CommonTowersScreen({ caseId, fetchImpl }: { caseId: string; fetchImpl?: FetchLike }) {
  const call = useApiCall<CommonData>(fetchImpl, ANALYSIS_TIMEOUT_MS);
  const [entities, setEntities] = useState<EntityDraft[]>([newEntity(), newEntity()]);
  const [period, setPeriod] = useState<PeriodDraft>(() => recentPeriod(365)); // the last 12 months until changed
  const active = useActiveNumbers(caseId);
  const [level, setLevel] = useState<"cell" | "site">("site");
  const [problem, setProblem] = useState<string | null>(null);
  // Kinds of the submitted identifiers, to label per-identifier results (no values kept).
  const [kinds, setKinds] = useState<Array<{ kind: string }>>([]);

  const submit = () => {
    const p = periodBody(period);
    const problemText = !p.ok ? p.problem : entityProblem(entities, 2, 10);
    setProblem(problemText);
    if (!p.ok || problemText) return;
    setKinds(entities.map((e) => ({ kind: e.kind })));
    void call.run({
      method: "POST",
      path: `${casePrefix(caseId)}/analysis/common-towers`,
      body: { time_from: p.time_from, time_to: p.time_to, entities: entityBody(entities), level },
    });
  };

  const data = call.state.status === "success" ? call.state.envelope.data : null;
  const results = asArray<CommonResult>(data?.results);

  return (
    <ScreenFrame view="common-towers" caseId={caseId}>
      <SafeForm label="Common tower query" onSubmit={submit}>
        <EntityFields entities={entities} onChange={setEntities} min={2} max={10} legend="Numbers or devices to compare" suggestions={active} />
        <PeriodFields period={period} onChange={setPeriod} />
        <fieldset>
          <legend>Compare by</legend>
          {(["site", "cell"] as const).map((l) => (
            <label key={l} className="inline">
              <input type="radio" name="common-level" checked={level === l} onChange={() => setLevel(l)} />{" "}
              {l === "site" ? "site – every cell at one location" : "cell – each individual cell"}
            </label>
          ))}
        </fieldset>
        <FormProblem problem={problem} />
        <button type="submit">Find common towers</button>
      </SafeForm>
      <CallStatus state={call.state} />
      {call.state.status === "success" && data && (
        <>
          {/* the notices that qualify a result are shown with the result, not above the form */}
          <IndicatorDisclaimer />
          <ServingTowerNotice />
          <ServerNotices meta={call.state.envelope.meta} />
          <Generated meta={call.state.envelope.meta} />
          <p>
            Rule version {ruleLabel(data.rule_version)} · records considered {text(data.records_considered)}
          </p>
          <PartialNotice partial={data.partial} />
          <Limitations items={data.limitations} />
          {counts(data.excluded_events).length > 0 && (
            <CountTable caption="Excluded events (not located / not attributed)" data={counts(data.excluded_events)} />
          )}
          {results.length > 0 && (
            <CorrelationGraph
              entityLabels={kinds.map((_, i) => `#${i + 1}`)}
              targets={results.map((r) => ({ key: r.key, label: r.site?.site_name ? String(r.site.site_name) : r.key }))}
              links={results.flatMap((r) =>
                asArray<PerEntity>(r.per_entity).map((pe) => ({ entity: pe.entity_index, target: r.key, weight: pe.event_count ?? 0 })),
              )}
            />
          )}
          {results.length === 0 ? (
            <>
              <EmptyState>No tower or site was shared by two or more identifiers in this period.</EmptyState>
              <NumberFormatHint entities={entities} />
            </>
          ) : (
            results.map((r) => (
              <section key={r.key} className="panel result" aria-label={`Shared ${text(r.level)}`}>
                <h4>
                  Shared {text(r.level)} <code>{r.key}</code> – {text(r.site?.site_name)} ({coords(r.site?.latitude, r.site?.longitude)})
                </h4>
                {r.tower && <p className="sub">Cell {text(asRecord(r.tower).logical_key)}</p>}
                <p>Identifiers sharing it: {text(r.entity_count)}</p>
                <table className="data-table">
                  <thead>
                    <tr>
                      <th>Identifier</th>
                      <th>Events</th>
                      <th>First seen</th>
                      <th>Last seen</th>
                      <th>Record ids</th>
                    </tr>
                  </thead>
                  <tbody>
                    {asArray<PerEntity>(r.per_entity).map((pe) => (
                      <tr key={pe.entity_index}>
                        <td>{entityLabel(pe.entity_index, kinds)}</td>
                        <td>{text(pe.event_count)}</td>
                        <td>{text(pe.first_seen)}</td>
                        <td>{text(pe.last_seen)}</td>
                        <td>
                          <RecordIds ids={pe.record_ids} />
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </section>
            ))
          )}
        </>
      )}
    </ScreenFrame>
  );
}
