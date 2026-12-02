/** D3-03 Subscriber / device timeline: POST /cases/{case}/locations/timeline (cursor paging). */
import { useMemo, useState } from "react";

import { ANALYSIS_TIMEOUT_MS, type FetchLike } from "../../api/cdr-location/client";
import { casePrefix } from "../../api/cdr-location/request";
import { useApiCall } from "../../api/cdr-location/useApiCall";
import { CallStatus, EmptyState, FormProblem } from "../../components/cdr-location/ApiStatus";
import { TowerStrip, towerStops } from "../../components/cdr-location/AnalysisParts";
import { useActiveNumbers } from "../../components/cdr-location/activeNumbers";
import { NOT_ATTRIBUTED, asArray, asRecord, duration, eventTime, locationStatusLabel, shortRef, text, unlocatedReason } from "../../components/cdr-location/format";
import { EntityFields, PeriodFields, SafeForm, entityBody, entityProblem, periodBody, recentPeriod, type EntityDraft, type PeriodDraft } from "../../components/cdr-location/forms";
import { MaskedIdentifier } from "../../components/cdr-location/MaskedIdentifier";
import { ServerNotices, ServingTowerNotice } from "../../components/cdr-location/Notices";
import { NumberFormatHint } from "../../components/cdr-location/NumberFormatHint";
import { towerLabel } from "../../components/cdr-location/towerKey";
import { casePath } from "../../app/cdr-location/routes";
import { Generated, ScreenFrame } from "./common";

type Counterpart = { role?: string; kind?: string; value?: string };
type TimelineEvent = {
  record_id: string;
  event_type?: string;
  event_start?: string;
  event_end?: string | null;
  duration_seconds?: number | null;
  role?: string | null;
  attribution?: string;
  location_status?: string;
  unlocated_reason?: string | null;
  network_generation?: string | null;
  tower?: Record<string, unknown> | null;
  area_code_mismatch?: boolean;
  counterparts?: Counterpart[];
  source?: { evidence_id?: string | null; row_number?: number | null; import_id?: string | null };
};

const EVENT_TYPES = ["voice", "sms", "data", "other"] as const;

type AnomalyFinding = { rule_id: string; description?: string; record_ids?: string[] };
type AnomalyData = { findings?: AnomalyFinding[]; records_considered?: number };
const TYPE_LABEL: Record<string, string> = { voice: "Call", sms: "SMS", data: "Data", other: "Other" };
const TYPE_CHIP: Record<string, string> = { voice: "Calls", sms: "SMS", data: "Data", other: "Other" };

type TimelineBody = Record<string, unknown>;

export function TimelineScreen({ caseId, fetchImpl }: { caseId: string; fetchImpl?: FetchLike }) {
  const call = useApiCall<TimelineEvent[]>(fetchImpl, ANALYSIS_TIMEOUT_MS);
  const anomalyCall = useApiCall<AnomalyData>(fetchImpl, ANALYSIS_TIMEOUT_MS);
  const [selected, setSelected] = useState<string | null>(null);
  const [towerFilter, setTowerFilter] = useState("");
  const [deviceFilter, setDeviceFilter] = useState("");
  const [statusFilter, setStatusFilter] = useState("");
  const [entities, setEntities] = useState<EntityDraft[]>([{ kind: "msisdn", value: "" }]);
  const [period, setPeriod] = useState<PeriodDraft>(() => recentPeriod(365)); // the last 12 months until changed
  const active = useActiveNumbers(caseId);
  const [eventTypes, setEventTypes] = useState<string[]>([]);
  const [limit, setLimit] = useState("100");
  const [problem, setProblem] = useState<string | null>(null);
  // The submitted body is kept in memory only, so "next page" repeats the same query.
  const [lastBody, setLastBody] = useState<TimelineBody | null>(null);
  const [pageNo, setPageNo] = useState(1);

  const path = `${casePrefix(caseId)}/locations/timeline`;

  const submit = () => {
    const p = periodBody(period);
    const n = Number(limit);
    let problemText = !p.ok ? p.problem : entityProblem(entities, 1, 1);
    if (!problemText && !(Number.isInteger(n) && n >= 1 && n <= 500)) problemText = "Page size must be 1–500.";
    setProblem(problemText);
    if (!p.ok || problemText) return;
    const body: TimelineBody = {
      time_from: p.time_from,
      time_to: p.time_to,
      entity: entityBody(entities)[0],
      limit: n,
      ...(eventTypes.length ? { event_types: eventTypes } : {}),
    };
    setLastBody(body);
    setPageNo(1);
    setSelected(null);
    anomalyCall.reset();
    void call.run({ method: "POST", path, body });
  };

  // Anomaly markers: the D3 data-quality check for the same identifier and period (a separate, explicit request).
  const markAnomalies = () => {
    if (!lastBody) return;
    void anomalyCall.run({
      method: "POST",
      path: `${casePrefix(caseId)}/analysis/anomalies`,
      body: { time_from: lastBody.time_from, time_to: lastBody.time_to, entities: [lastBody.entity] },
    });
  };

  const nextCursor = call.state.status === "success" ? call.state.envelope.page?.next_cursor ?? null : null;
  const next = () => {
    if (!lastBody || !nextCursor) return;
    setPageNo(pageNo + 1);
    void call.run({ method: "POST", path, body: { ...lastBody, cursor: nextCursor } });
  };

  const events = call.state.status === "success" ? asArray<TimelineEvent>(call.state.envelope.data) : null;
  const meta = call.state.status === "success" ? call.state.envelope.meta : undefined;

  // Chronological order and client-side filters over the returned page (no extra request).
  const ordered = useMemo(
    () => [...(events ?? [])].sort((a, b) => String(a.event_start ?? "").localeCompare(String(b.event_start ?? ""))),
    [events],
  );
  const visible = useMemo(() => {
    const t = towerFilter.trim().toLowerCase();
    const d = deviceFilter.trim().toLowerCase();
    return ordered.filter((e) => {
      const tower = asRecord(e.tower);
      if (t && !`${text(tower.site_name)} ${text(tower.logical_key)}`.toLowerCase().includes(t)) return false;
      if (d && !asArray<Counterpart>(e.counterparts).some((c) => (c.kind === "imei" || c.kind === "imsi") && String(c.value ?? "").toLowerCase().includes(d))) return false;
      if (statusFilter === "located" && e.location_status !== "located") return false;
      if (statusFilter === "unlocated" && (e.location_status === "located" || NOT_ATTRIBUTED.has(String(e.location_status)))) return false;
      if (statusFilter === "not_attributed" && !NOT_ATTRIBUTED.has(String(e.location_status))) return false;
      return true;
    });
  }, [ordered, towerFilter, deviceFilter, statusFilter]);
  const stops = useMemo(() => towerStops(visible), [visible]);
  const findings = anomalyCall.state.status === "success" ? asArray<AnomalyFinding>(anomalyCall.state.envelope.data?.findings) : null;
  const flagged = (id: string): string[] => (findings ?? []).filter((f) => asArray<string>(f.record_ids).includes(id)).map((f) => f.rule_id);
  const detail = selected ? ordered.find((e) => e.record_id === selected) : undefined;

  return (
    <ScreenFrame view="timeline" caseId={caseId} title="Timeline">
      <section className="panel" aria-label="Timeline filters">
      <SafeForm label="Timeline query" onSubmit={submit}>
        <EntityFields entities={entities} onChange={setEntities} min={1} max={1} legend="Number or device" suggestions={active} />
        <PeriodFields period={period} onChange={setPeriod} />
        <fieldset className="chip-group">
          <legend>Event types (leave empty for all)</legend>
          {EVENT_TYPES.map((t) => (
            <label key={t} className="inline chip-check">
              <input
                type="checkbox"
                checked={eventTypes.includes(t)}
                onChange={(e) => setEventTypes(e.target.checked ? [...eventTypes, t] : eventTypes.filter((x) => x !== t))}
              />{" "}
              {TYPE_CHIP[t]}
            </label>
          ))}
        </fieldset>
        <details className="more-filters" data-section="more-options">
          <summary>More options</summary>
          <label>
            Rows per page (1–500)
            <input type="number" min={1} max={500} value={limit} onChange={(e) => setLimit(e.target.value)} />
          </label>
        </details>
        <FormProblem problem={problem} />
        <div className="form-actions">
          <button type="submit">Show timeline</button>
        </div>
      </SafeForm>
      </section>
      <CallStatus state={call.state} />
      {meta && (
        <>
          {/* the notice that qualifies a location result is shown with the result, not above the form */}
          <ServingTowerNotice />
          <ServerNotices meta={{ disclaimer: meta.disclaimer }} />
          <Generated meta={meta} />
          {events && events.length > 0 && (
            <p className="summary-line" data-section="timeline-summary">
              <strong>{events.length}</strong> event{events.length === 1 ? "" : "s"} on this page
              {(["voice", "sms", "data", "other"] as const)
                .map((k) => [TYPE_CHIP[k], events.filter((e) => (e.event_type ?? "other") === k).length] as const)
                .filter(([, n]) => n > 0)
                .map(([label, n]) => ` · ${n} ${label.toLowerCase()}`)
                .join("")}
              {(() => {
                const located = events.filter((e) => e.location_status === "located").length;
                const attributed = events.filter((e) => NOT_ATTRIBUTED.has(String(e.location_status))).length;
                const notLocated = events.length - located - attributed;
                // "not located" stays when there are no other reasons, so the line never loses it; zero counts are left out otherwise
                return ` · ${located} located` + (notLocated > 0 || attributed === 0 ? `, ${notLocated} not located` : "") + (attributed > 0 ? `, ${attributed} not attributed to this number` : "");
              })()}
            </p>
          )}
          {typeof meta.consistency === "string" && meta.consistency !== "unspecified" && <p>Source consistency: {meta.consistency}</p>}
        </>
      )}
      {events && events.length === 0 && (
        <>
          <EmptyState>No events for this identifier and period.</EmptyState>
          <NumberFormatHint entities={entities} />
        </>
      )}
      {events && events.length > 0 && (
        <>
          <section className="panel" aria-label="Tower movement strip">
            <h3>Tower movement strip</h3>
            <TowerStrip stops={stops} />
            <p className="hint">Consecutive events at the same tower form one stop; an event without a located tower is shown as “no location”, and one whose cell belongs to the other party as “not attributed”; neither is ever placed.</p>
            <p className="hint">Counterpart identifiers are shown masked, as returned by the server.</p>
          </section>
          <section className="panel" aria-label="Filter results">
            <div className="filter-row">
              <label>
                Tower
                <input type="text" value={towerFilter} placeholder="site name or cell key" onChange={(e) => setTowerFilter(e.target.value)} />
              </label>
              <label>
                IMEI / IMSI (as masked)
                <input type="text" value={deviceFilter} placeholder="visible digits of a masked value" onChange={(e) => setDeviceFilter(e.target.value)} />
              </label>
              <label>
                Location
                <select value={statusFilter} onChange={(e) => setStatusFilter(e.target.value)}>
                  <option value="">All events</option>
                  <option value="located">Located</option>
                  <option value="unlocated">Not located</option>
                  <option value="not_attributed">Not attributed to this number</option>
                </select>
              </label>
              <button type="button" onClick={markAnomalies} disabled={anomalyCall.state.status === "loading"}>
                Mark anomalies
              </button>
              <span className="hint" data-section="filter-count">Showing {visible.length} of {ordered.length} events on this page.</span>
            </div>
            <CallStatus state={anomalyCall.state} />
            {findings && (
              <p className="hint" data-section="anomaly-result">
                {findings.length === 0
                  ? "The data-quality check returned no finding for this identifier and period: no event is marked."
                  : `${findings.length} data-quality finding(s) returned; events they refer to are marked.`}
              </p>
            )}
          </section>
        </>
      )}
      {events && events.length > 0 && visible.length === 0 && <EmptyState>No event on this page matches the filters.</EmptyState>}
      {events && visible.length > 0 && (
        <div className="timeline-grid">
        <div className="table-scroll">
        <table className="data-table">
          <caption>Events – page {pageNo}</caption>
          <thead>
            <tr>
              <th>Start</th>
              <th>Type</th>
              <th>Role</th>
              <th>Location</th>
              <th>Serving tower (approx.)</th>
              <th>Counterparts (masked)</th>
              <th>Source</th>
            </tr>
          </thead>
          <tbody>
            {visible.map((e) => {
              const tower = asRecord(e.tower);
              const marks = flagged(e.record_id);
              return (
                <tr key={e.record_id} data-location-status={e.location_status} className={selected === e.record_id ? "selected" : undefined} tabIndex={0} aria-selected={selected === e.record_id} onClick={() => setSelected(e.record_id)} onKeyDown={(k) => { if (k.key === "Enter") setSelected(e.record_id); }}>
                  <td>
                    {eventTime(e.event_start)}
                    {e.duration_seconds != null && <div className="sub">{duration(e.duration_seconds)}</div>}
                  </td>
                  <td>
                    <span className={`type-chip type-${text(e.event_type)}`}>{TYPE_LABEL[String(e.event_type)] ?? text(e.event_type)}</span>
                    {marks.map((m) => <span key={m} className="flag" title="Data-quality finding returned for this identifier">Anomaly {m}</span>)}
                    {e.area_code_mismatch && <span className="flag" title="The area code of the record differs from the matched tower">Data-quality marker</span>}
                  </td>
                  <td>{text(e.role)}</td>
                  <td>
                    {locationStatusLabel(e.location_status)}
                    {e.location_status !== "located" && e.unlocated_reason && <div className="sub">{unlocatedReason(e.unlocated_reason)}</div>}
                    {e.area_code_mismatch && <div className="sub warn">area code mismatch</div>}
                  </td>
                  <td>
                    {e.tower ? (
                      <>
                        {towerLabel(tower.logical_key) ?? text(tower.site_name)}
                        {tower.site_name ? <span className="sub"> {text(tower.site_name)}</span> : null}
                      </>
                    ) : (
                      "no location"
                    )}
                  </td>
                  <td>
                    {asArray<Counterpart>(e.counterparts).map((c, i) => (
                      <div key={i}>
                        {text(c.role)} {text(c.kind)}:{" "}
                        <MaskedIdentifier value={typeof c.value === "string" ? c.value : ""} kind={String(c.kind ?? "")} />
                      </div>
                    ))}
                  </td>
                  <td>
                    {shortRef(e.source?.evidence_id)} · row {text(e.source?.row_number)}
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
        </div>
        <aside className="results-panel detail-panel" aria-label="Event details">
          <section className="results-section">
            <h3>Event details</h3>
            {!detail ? (
              <p className="hint">Select an event in the table to see its details and evidence reference.</p>
            ) : (
              <dl className="facts event-detail" data-section="event-detail">
                <div className="fact"><dt>Start</dt><dd>{eventTime(detail.event_start)}</dd></div>
                <div className="fact"><dt>End</dt><dd>{eventTime(detail.event_end)}</dd></div>
                <div className="fact"><dt>Attribution</dt><dd>{text(detail.attribution)}</dd></div>
                <div className="fact"><dt>Record</dt><dd><code>{detail.record_id}</code></dd></div>
                <div className="fact"><dt>Type</dt><dd>{TYPE_LABEL[String(detail.event_type)] ?? text(detail.event_type)} ({text(detail.role)})</dd></div>
                <div className="fact"><dt>Duration</dt><dd>{detail.duration_seconds != null ? `${detail.duration_seconds} s` : "–"}</dd></div>
                <div className="fact"><dt>Location</dt><dd>{text(detail.location_status)}{detail.unlocated_reason ? ` (${detail.unlocated_reason})` : ""}</dd></div>
                <div className="fact"><dt>Tower</dt><dd>{detail.tower ? `${text(asRecord(detail.tower).site_name)} · ${text(detail.network_generation)}` : "none"}</dd></div>
                <div className="fact"><dt>Evidence</dt><dd>{text(detail.source?.evidence_id)}</dd></div>
                <div className="fact"><dt>Source row</dt><dd>{text(detail.source?.row_number)} · import {text(detail.source?.import_id)}</dd></div>
                <div className="fact"><dt>Markers</dt><dd>{[...flagged(detail.record_id), ...(detail.area_code_mismatch ? ["area code differs from the tower"] : [])].join(", ") || "none"}</dd></div>
                <div className="fact"><dt>Trail</dt><dd><a href={casePath(caseId, "custody")}>Chain of custody</a> · <a href={casePath(caseId, "evidence")}>Verify evidence</a></dd></div>
              </dl>
            )}
          </section>
        </aside>
        </div>
      )}
      {nextCursor && (
        <button type="button" onClick={next}>
          Next page
        </button>
      )}
    </ScreenFrame>
  );
}
