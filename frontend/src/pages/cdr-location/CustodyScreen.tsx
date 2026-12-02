/**
 * D3-12 Chain of custody (C-06): GET /cases/{case}/custody, chronological.
 * `meta.completeness` (incomplete page, MISSING steps) is shown prominently; nothing is
 * reconstructed by the client.
 */
import { useCallback, useEffect, useState } from "react";

import type { FetchLike } from "../../api/cdr-location/client";
import { casePrefix, query } from "../../api/cdr-location/request";
import { useApiCall } from "../../api/cdr-location/useApiCall";
import { CallStatus, EmptyState, FormProblem } from "../../components/cdr-location/ApiStatus";
import { asArray, asRecord, isRef, shortWhen } from "../../components/cdr-location/format";
import { SafeForm, toIsoWithOffset } from "../../components/cdr-location/forms";
import { ServerNotices, plainNotice } from "../../components/cdr-location/Notices";
import { ScreenFrame } from "./common";
import { ANALYSIS_EVENT, EVENT_TYPE_PATTERN, EventDetail, EventSummary, EventTable, LifecycleTimeline, eventName, type EventView } from "./EventTable";

type Filters = { evidenceRef: string; from: string; to: string; eventType: string };
const NONE: Filters = { evidenceRef: "", from: "", to: "", eventType: "" };

function problemOf(f: Filters): string | null {
  if (f.evidenceRef && !isRef(f.evidenceRef)) return "Evidence reference: letters, digits, . _ : - only (max 128).";
  if (f.from && !toIsoWithOffset(f.from)) return "Enter a valid start time.";
  if (f.to && !toIsoWithOffset(f.to)) return "Enter a valid end time.";
  if (f.eventType && !EVENT_TYPE_PATTERN.test(f.eventType)) return "Event type: lower-case letters, digits, _ and . only.";
  return null;
}

function Completeness({ value, filtered }: { value: unknown; filtered: boolean }) {
  const c = asRecord(value);
  const missing = asArray<unknown>(c.missing_steps).filter((s): s is string => typeof s === "string");
  const complete = c.complete_page === true;
  const fine = complete && missing.length === 0;
  return (
    <section
      className={fine ? "completeness completeness-ok" : "completeness completeness-warning"}
      data-section="completeness"
      role="note"
    >
      {!fine && <h3>Record completeness</h3>}
      {"complete_page" in c ? (
        <p data-complete-page={complete ? "true" : "false"}>
          {complete
            ? missing.length === 0
              ? `Complete: all matching custody events are listed and no missing step is reported${filtered ? " (the missing-step check only covers a single evidence reference)" : ""}.`
              : "This page contains all matching custody events."
            : "INCOMPLETE PAGE – more custody events exist; load the next page before relying on this chain."}
        </p>
      ) : (
        <p>Completeness not reported by the API.</p>
      )}
      {missing.length > 0 && (
        <div>
          <p>
            <strong>MISSING steps</strong> (expected for this item but not recorded):
          </p>
          <ul>
            {missing.map((s) => (
              <li key={s}>
                <code>{s}</code>
              </li>
            ))}
          </ul>
        </div>
      )}
    </section>
  );
}

export function CustodyScreen({ caseId, fetchImpl }: { caseId: string; fetchImpl?: FetchLike }) {
  const call = useApiCall<EventView[]>(fetchImpl);
  const trail = useApiCall<EventView[]>(fetchImpl);  // audit trail: where analysis and export actions are recorded
  const [draft, setDraft] = useState<Filters>(NONE);
  const [applied, setApplied] = useState<Filters>(NONE);
  const [cursor, setCursor] = useState<string | null>(null);
  const [problem, setProblem] = useState<string | null>(null);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const { run } = call;

  const load = useCallback(
    (f: Filters, c: string | null) => {
      setApplied(f);
      setSelectedId(null);
      setCursor(c);
      void run({
        method: "GET",
        path:
          `${casePrefix(caseId)}/custody` +
          query({
            evidence_ref: f.evidenceRef,
            time_from: f.from ? toIsoWithOffset(f.from) : undefined,
            time_to: f.to ? toIsoWithOffset(f.to) : undefined,
            event_type: f.eventType,
            limit: 100,
            cursor: c,
          }),
      });
    },
    [caseId, run],
  );

  useEffect(() => load(NONE, null), [load]);
  const { run: runTrail } = trail;
  useEffect(() => {
    void runTrail({ method: "GET", path: `${casePrefix(caseId)}/audit` + query({ limit: 200 }) });
  }, [caseId, runTrail]);

  const events = call.state.status === "success" ? asArray<EventView>(call.state.envelope.data) : null;
  const meta = call.state.status === "success" ? call.state.envelope.meta : undefined;
  const next = call.state.status === "success" ? call.state.envelope.page?.next_cursor ?? null : null;
  const set = (patch: Partial<Filters>) => setDraft({ ...draft, ...patch });
  const eventTypes = [...new Set((events ?? []).map((e) => e.event_type).filter((v): v is string => typeof v === "string"))].sort();
  const analysis = trail.state.status === "success"
    ? asArray<EventView>(trail.state.envelope.data).filter((e) => typeof e.event_type === "string" && ANALYSIS_EVENT.test(e.event_type))
    : null;

  return (
    <ScreenFrame view="custody" caseId={caseId} title="Chain of custody">
      <p className="hint">Read-only record of what happened to the evidence, oldest first. Only recorded events are shown; none are reconstructed.</p>
      <SafeForm
        label="Custody filters"
        onSubmit={() => {
          const p = problemOf(draft);
          setProblem(p);
          if (!p) load(draft, null);
        }}
      >
        <div className="filters">
          <label>
            Evidence reference
            <input type="text" autoComplete="off" value={draft.evidenceRef} onChange={(e) => set({ evidenceRef: e.target.value })} />
          </label>
          <label>
            From
            <input type="datetime-local" value={draft.from} onChange={(e) => set({ from: e.target.value })} />
          </label>
          <label>
            To
            <input type="datetime-local" value={draft.to} onChange={(e) => set({ to: e.target.value })} />
          </label>
          <label>
            Event type
            <input type="text" autoComplete="off" list="custody-event-types" placeholder="all types" value={draft.eventType} onChange={(e) => set({ eventType: e.target.value })} />
          </label>
          <datalist id="custody-event-types">
            {eventTypes.map((e) => <option key={e} value={e} label={eventName(e)} />)}
          </datalist>
        </div>
        <FormProblem problem={problem} />
        <button type="submit">Apply filters</button>
      </SafeForm>
      <CallStatus state={call.state} />
      {meta && <Completeness value={meta.completeness} filtered={Boolean(applied.from || applied.to || applied.eventType || applied.evidenceRef)} />}
      {events && events.length === 0 && <EmptyState>No custody events recorded for these filters.</EmptyState>}
      {events && events.length > 0 && <EventSummary events={events} />}
      {events && events.length > 0 && <LifecycleTimeline events={[...events, ...(analysis ?? [])]} />}
      {events && events.length > 0 && (
        <div className="timeline-grid">
          <EventTable events={events} caption="Custody events (oldest first)" selectedId={selectedId} onSelect={setSelectedId} />
          <EventDetail event={events.find((e) => e.event_id === selectedId) ?? null} caseId={caseId} />
        </div>
      )}
      {analysis && (
        <section className="panel" data-section="analysis-actions" aria-label="Analysis and export actions">
          <h3>Analysis and export actions on this case</h3>
          <p className="hint">Recorded in the audit trail: who analysed or exported the case data, and when.</p>
          {analysis.length === 0 ? (
            <p className="sub">No analysis or export action is recorded in the first 200 audit events of this case.</p>
          ) : (
            <div className="table-scroll">
              <table className="data-table">
                <caption>Analysis and export actions (as returned by the audit store)</caption>
                <thead>
                  <tr><th>When</th><th>Action</th><th>Who</th><th>Outcome</th></tr>
                </thead>
                <tbody>
                  {analysis.slice(0, 50).map((e) => (
                    <tr key={e.event_id}>
                      <td className="nowrap" title={String(e.occurred_at)}>{shortWhen(e.occurred_at)}</td>
                      <td title={String(e.event_type)}>{eventName(e.event_type)}</td>
                      <td>{String(e.actor ?? "")}</td>
                      <td>{String(e.outcome ?? "")}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
          {analysis.length > 50 && <p className="sub">{analysis.length - 50} more analysis actions are in the audit trail.</p>}
        </section>
      )}
      <details className="limits" data-section="about-record">
        <summary>About this record</summary>
        <p className="notice" data-notice="store-source">
          Read-only view of the shared custody store. In development this is a synthetic development store: events
          that the location module records locally reach the store only when the store is connected (an external integration that is not yet connected).
        </p>
        {meta && typeof asRecord(meta.completeness).notice === "string" && <p className="sub">Notice: {plainNotice(String(asRecord(meta.completeness).notice))}</p>}
        {meta && <ServerNotices meta={meta} />}
      </details>
      <div className="pager">
        {cursor && (
          <button type="button" onClick={() => load(applied, null)}>
            First page
          </button>
        )}
        {next && (
          <button type="button" onClick={() => load(applied, next)}>
            Next page
          </button>
        )}
      </div>
    </ScreenFrame>
  );
}
