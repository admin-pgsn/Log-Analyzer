/**
 * D3-04 Movement trajectory: POST /cases/{case}/locations/movement.
 * Stays and straight-line segments between serving-tower sites. No speed is shown or computed.
 */
import { useState } from "react";

import { ANALYSIS_TIMEOUT_MS, type FetchLike } from "../../api/cdr-location/client";
import { casePrefix } from "../../api/cdr-location/request";
import { useApiCall } from "../../api/cdr-location/useApiCall";
import { CallStatus, EmptyState, FormProblem } from "../../components/cdr-location/ApiStatus";
import { asArray, coords, counts, distance, duration, text } from "../../components/cdr-location/format";
import { useActiveNumbers } from "../../components/cdr-location/activeNumbers";
import { EntityFields, PeriodFields, SafeForm, entityBody, entityProblem, periodBody, recentPeriod, type EntityDraft, type PeriodDraft } from "../../components/cdr-location/forms";
import { MovementSummary } from "../../components/cdr-location/MovementSummary";
import { NumberFormatHint } from "../../components/cdr-location/NumberFormatHint";
import { PartialNotice, ServerNotices, ServingTowerNotice, TowerDataNotice, plainNotice } from "../../components/cdr-location/Notices";
import { CountTable, Generated, Limitations, RecordIds, ScreenFrame } from "./common";

type Stay = {
  site_key?: string;
  latitude?: number;
  longitude?: number;
  site_name?: string | null;
  first_seen?: string;
  last_seen?: string;
  event_count?: number;
  record_ids?: string[];
};
type Segment = {
  from_stay?: number;
  to_stay?: number;
  depart?: string;
  arrive?: string;
  elapsed_seconds?: number;
  straight_line_distance_m?: number;
  same_site?: boolean;
  uncertain?: boolean;
  events_without_location_between?: Record<string, number>;
};
type Movement = {
  stays?: Stay[];
  segments?: Segment[];
  trailing_events_without_location?: Record<string, number>;
  location_status_counts?: Record<string, number>;
  records_considered?: number;
  partial?: boolean;
  notice?: string;
  limitations?: string[];
};

export const ROUTE_NOTICE = "Sequence of serving-tower sites – not a travelled route";

export function MovementScreen({ caseId, fetchImpl }: { caseId: string; fetchImpl?: FetchLike }) {
  const call = useApiCall<Movement>(fetchImpl, ANALYSIS_TIMEOUT_MS);
  const [entities, setEntities] = useState<EntityDraft[]>([{ kind: "msisdn", value: "" }]);
  const [period, setPeriod] = useState<PeriodDraft>(() => recentPeriod(365)); // the last 12 months until changed
  const active = useActiveNumbers(caseId);
  const [problem, setProblem] = useState<string | null>(null);

  const submit = () => {
    const p = periodBody(period);
    const problemText = !p.ok ? p.problem : entityProblem(entities, 1, 1);
    setProblem(problemText);
    if (!p.ok || problemText) return;
    void call.run({
      method: "POST",
      path: `${casePrefix(caseId)}/locations/movement`,
      body: { time_from: p.time_from, time_to: p.time_to, entity: entityBody(entities)[0] },
    });
  };

  const data = call.state.status === "success" ? call.state.envelope.data : null;
  const stays = asArray<Stay>(data?.stays);
  const segments = asArray<Segment>(data?.segments);

  return (
    <ScreenFrame view="movement" caseId={caseId}>
      <SafeForm label="Movement query" onSubmit={submit}>
        <EntityFields entities={entities} onChange={setEntities} min={1} max={1} legend="Number or device" suggestions={active} />
        <PeriodFields period={period} onChange={setPeriod} />
        <FormProblem problem={problem} />
        <button type="submit">Show trajectory</button>
      </SafeForm>
      <CallStatus state={call.state} />
      {call.state.status === "success" && data && (
        <>
          {/* the notices that qualify a movement result are shown with the result, not above the form */}
          <p className="notice notice-warning" data-notice="route">
            {ROUTE_NOTICE}. Distances are straight lines between sites; no speed is calculated.
          </p>
          <ServingTowerNotice />
          <ServerNotices meta={call.state.envelope.meta} />
          <Generated meta={call.state.envelope.meta} />
          {data.notice && <p className="notice">Notice: {plainNotice(data.notice)}</p>}
          <PartialNotice partial={data.partial} />
          <p>Records considered: {text(data.records_considered)}</p>
          <section className="panel" aria-label="Movement summary">
            <h3>Movement summary</h3>
            <MovementSummary data={data} />
          </section>
          {counts(data.location_status_counts).length > 0 && (
            <CountTable caption="Location status" data={counts(data.location_status_counts)} />
          )}
          {stays.length === 0 ? (
            <>
              <EmptyState>No located stays for this identifier and period.</EmptyState>
              <NumberFormatHint entities={entities} />
              <TowerDataNotice />
            </>
          ) : (
            <table className="data-table">
              <caption>Stays at serving-tower sites (approximate)</caption>
              <thead>
                <tr>
                  <th>#</th>
                  <th>Site</th>
                  <th>Coordinates</th>
                  <th>First seen</th>
                  <th>Last seen</th>
                  <th>Events</th>
                  <th>Records</th>
                </tr>
              </thead>
              <tbody>
                {stays.map((s, i) => (
                  <tr key={i}>
                    <td>{i}</td>
                    <td>{text(s.site_name)}</td>
                    <td>{coords(s.latitude, s.longitude)}</td>
                    <td>{text(s.first_seen)}</td>
                    <td>{text(s.last_seen)}</td>
                    <td>{text(s.event_count)}</td>
                    <td>
                      <RecordIds ids={s.record_ids} />
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
          {segments.length > 0 && (
            <table className="data-table">
              <caption>Segments between stays (straight line; not a travelled route)</caption>
              <thead>
                <tr>
                  <th>From → to</th>
                  <th>Depart</th>
                  <th>Arrive</th>
                  <th>Elapsed</th>
                  <th>Straight-line distance</th>
                  <th>Same site</th>
                  <th>Uncertain</th>
                  <th>Events without location between</th>
                </tr>
              </thead>
              <tbody>
                {segments.map((g, i) => (
                  <tr key={i} data-uncertain={g.uncertain ? "true" : "false"}>
                    <td>
                      {text(g.from_stay)} → {text(g.to_stay)}
                    </td>
                    <td>{text(g.depart)}</td>
                    <td>{text(g.arrive)}</td>
                    <td>{duration(g.elapsed_seconds)}</td>
                    <td>{distance(g.straight_line_distance_m)}</td>
                    <td>{text(g.same_site)}</td>
                    <td>{g.uncertain ? "UNCERTAIN" : "no"}</td>
                    <td>
                      {counts(g.events_without_location_between)
                        .map(([k, v]) => `${k}: ${v}`)
                        .join(", ") || "–"}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
          {counts(data.trailing_events_without_location).length > 0 && (
            <CountTable
              caption="Events without location after the last stay"
              data={counts(data.trailing_events_without_location)}
            />
          )}
          <Limitations items={data.limitations} />
        </>
      )}
    </ScreenFrame>
  );
}
