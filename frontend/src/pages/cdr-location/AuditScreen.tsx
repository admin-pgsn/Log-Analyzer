/** D3-11 Audit trail (read-only, C-05): GET /cases/{case}/audit with filters and cursor paging. */
import { useCallback, useEffect, useState } from "react";

import type { FetchLike } from "../../api/cdr-location/client";
import { casePrefix, query } from "../../api/cdr-location/request";
import { useApiCall } from "../../api/cdr-location/useApiCall";
import { CallStatus, EmptyState, FormProblem } from "../../components/cdr-location/ApiStatus";
import { asArray, isRef } from "../../components/cdr-location/format";
import { SafeForm, toIsoWithOffset } from "../../components/cdr-location/forms";
import { ServerNotices } from "../../components/cdr-location/Notices";
import { ScreenFrame } from "./common";
import { EVENT_TYPE_PATTERN, EventDetail, EventSummary, EventTable, LifecycleTimeline, TARGET_TYPE_PATTERN, eventName, type EventView } from "./EventTable";

type Filters = { from: string; to: string; eventType: string; targetType: string; targetId: string };
const NONE: Filters = { from: "", to: "", eventType: "", targetType: "", targetId: "" };

function problemOf(f: Filters): string | null {
  if (f.from && !toIsoWithOffset(f.from)) return "Enter a valid start time.";
  if (f.to && !toIsoWithOffset(f.to)) return "Enter a valid end time.";
  if (f.eventType && !EVENT_TYPE_PATTERN.test(f.eventType)) return "Event type: lower-case letters, digits, _ and . only.";
  if (f.targetType && !TARGET_TYPE_PATTERN.test(f.targetType)) return "Target type: lower-case letters, digits and _ only.";
  if (f.targetId && !isRef(f.targetId)) return "Target id: letters, digits, . _ : - only (max 128).";
  return null;
}

export function AuditScreen({ caseId, fetchImpl }: { caseId: string; fetchImpl?: FetchLike }) {
  const call = useApiCall<EventView[]>(fetchImpl);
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
          `${casePrefix(caseId)}/audit` +
          query({
            time_from: f.from ? toIsoWithOffset(f.from) : undefined,
            time_to: f.to ? toIsoWithOffset(f.to) : undefined,
            event_type: f.eventType,
            target_type: f.targetType,
            target_id: f.targetId,
            limit: 50,
            cursor: c,
          }),
      });
    },
    [caseId, run],
  );

  useEffect(() => load(NONE, null), [load]);

  const events = call.state.status === "success" ? asArray<EventView>(call.state.envelope.data) : null;
  const next = call.state.status === "success" ? call.state.envelope.page?.next_cursor ?? null : null;
  const set = (patch: Partial<Filters>) => setDraft({ ...draft, ...patch });
  const eventTypes = [...new Set((events ?? []).map((e) => e.event_type).filter((v): v is string => typeof v === "string"))].sort();

  return (
    <ScreenFrame view="audit" caseId={caseId} title="Audit trail">
      <p className="hint">Read-only record of what was done in this case. Nothing here can be changed.</p>
      <SafeForm
        label="Audit filters"
        onSubmit={() => {
          const p = problemOf(draft);
          setProblem(p);
          if (!p) load(draft, null);
        }}
      >
        <div className="filters">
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
            <input type="text" autoComplete="off" list="audit-event-types" placeholder="all types" value={draft.eventType} onChange={(e) => set({ eventType: e.target.value })} />
          </label>
          <datalist id="audit-event-types">
            {eventTypes.map((e) => <option key={e} value={e} label={eventName(e)} />)}
          </datalist>
        </div>
        <details className="more-filters" data-section="more-filters">
          <summary>More filters</summary>
          <div className="filters">
            <label>
              Target type
              <input type="text" autoComplete="off" value={draft.targetType} onChange={(e) => set({ targetType: e.target.value })} />
            </label>
            <label>
              Target id
              <input type="text" autoComplete="off" value={draft.targetId} onChange={(e) => set({ targetId: e.target.value })} />
            </label>
          </div>
        </details>
        <FormProblem problem={problem} />
        <button type="submit">Apply filters</button>
      </SafeForm>
      <CallStatus state={call.state} />
      {call.state.status === "error" && call.state.failure.kind === "forbidden" && (
        <p className="hint" data-hint="audit-permission">
          Viewing the audit trail requires the permission <code>cdr.d3.audit.read</code> (decided by the server). In the
          SYNTHETIC SAMPLE-D3-v1 development policy, user-01 does not hold it (user-02 does).
        </p>
      )}
      {events && events.length === 0 && <EmptyState>No audit events match these filters.</EmptyState>}
      {events && events.length > 0 && <EventSummary events={events} />}
      {events && events.length > 0 && <LifecycleTimeline events={events} />}
      {events && events.length > 0 && (
        <div className="timeline-grid">
          <EventTable events={events} caption="Audit events" selectedId={selectedId} onSelect={setSelectedId} />
          <EventDetail event={events.find((e) => e.event_id === selectedId) ?? null} caseId={caseId} />
        </div>
      )}
      <details className="limits" data-section="about-record">
        <summary>About this record</summary>
        <p className="notice" data-notice="store-source">
          Read-only view of the shared audit store. In development this is a synthetic development store: events
          that the location module records locally reach the store only when the store is connected (an external integration that is not yet connected).
        </p>
        {call.state.status === "success" && <ServerNotices meta={call.state.envelope.meta} />}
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
