import { casePath } from "../../app/cdr-location/routes";
import { asRecord, eventTime, isUuid, shortWhen, text } from "../../components/cdr-location/format";

/** Source-module codes of the event envelope, shown with the name of the feature area the investigator knows. */
const MODULE_NAMES: Record<string, string> = { D1: "Import & Evidence", D2: "Search & Analytics", D3: "Location" };
function moduleName(value: unknown): string {
  const code = text(value);
  return MODULE_NAMES[code] ?? code;
}

/** An event type in words: "file.received" -> "File received", "analytics.top_contacts" -> "Analytics: top contacts". The code stays in the details. */
export function eventName(type: unknown): string {
  const code = text(type);
  if (code === "–") return code;
  const [head, ...rest] = code.split(".");
  const words = (v: string) => v.replace(/_/g, " ");
  const cap = (v: string) => v.charAt(0).toUpperCase() + v.slice(1);
  if (!rest.length) return cap(words(head));
  return head === "analytics" ? `Analytics: ${words(rest.join(" "))}` : cap(`${words(head)} ${words(rest.join(" "))}`);
}

/** A target in words: a UUID is shortened, an API resource shows its last part ("api:cdr:analytics:top-contacts" -> "top contacts"). */
export function targetText(target: { type?: string; id?: string } | undefined): string {
  const type = text(target?.type);
  const id = text(target?.id);
  if (id === "–") return type;
  const uuid: boolean = isUuid(id);
  const apiResource: boolean = id.startsWith("api:");
  const shown = uuid ? id.slice(0, 8) : apiResource ? (id.split(":").pop() ?? id).replace(/[-_]/g, " ") : id;
  return type === "api_resource" ? shown : `${type.replace(/_/g, " ")} ${shown}`;
}

export type EventView = {
  event_id: string;
  event_kind?: string;
  event_type?: string;
  occurred_at?: string;
  source_module?: string;
  actor?: string | null;
  effective_identity?: string | null;
  via_service?: string | null;
  target?: { type?: string; id?: string };
  outcome?: string | null;
  correlation?: { request_id?: string | null; decision_id?: string | null; receipt_id?: string | null };
  details?: unknown;
};

const LONG_DIGITS = /\d{7,}/g;

/** Server details are already masked; long digit runs are hidden again as a second guard. */
export function safeDetails(details: unknown): string {
  try {
    return JSON.stringify(details ?? {}, null, 1).replace(LONG_DIGITS, "[hidden]");
  } catch {
    return "{}";
  }
}

export function EventTable({
  events,
  caption,
  selectedId,
  onSelect,
}: {
  events: EventView[];
  caption: string;
  selectedId?: string | null;
  onSelect?: (id: string) => void;
}) {
  return (
    <div className="table-scroll">
    <table className="data-table">
      <caption>{caption}</caption>
      <thead>
        <tr>
          <th>When</th>
          <th>Event</th>
          <th>Who</th>
          <th>Target</th>
          <th>Outcome</th>
        </tr>
      </thead>
      <tbody>
        {events.map((e) => {
          const target = asRecord(e.target);
          return (
            <tr
              key={e.event_id}
              data-event-id={e.event_id}
              className={selectedId === e.event_id ? "selected" : undefined}
              aria-selected={onSelect ? selectedId === e.event_id : undefined}
              tabIndex={onSelect ? 0 : undefined}
              onClick={onSelect ? () => onSelect(e.event_id) : undefined}
              onKeyDown={onSelect ? (k) => { if (k.key === "Enter") onSelect(e.event_id); } : undefined}
            >
              <td className="nowrap" title={text(e.occurred_at)}>{eventTime(e.occurred_at)}</td>
              <td title={text(e.event_type)}>
                {eventName(e.event_type)}
                <div className="sub">
                  {moduleName(e.source_module)}
                </div>
              </td>
              <td>
                {text(e.actor)}
                {e.effective_identity && e.effective_identity !== e.actor ? <div className="sub">as {text(e.effective_identity)}</div> : null}
              </td>
              <td title={`${text(target.type)} ${text(target.id)}`}>{targetText(target)}</td>
              <td><span className={`chip outcome-${text(e.outcome)}`}>{text(e.outcome)}</span></td>
            </tr>
          );
        })}
      </tbody>
    </table>
    </div>
  );
}

/** Analysis and export actions of a case as they appear in the audit trail (the chain of custody screen lists them next to the
 * custody events, so imported AND analysed data are documented together). Nothing is inferred beyond the type name. */
export const ANALYSIS_EVENT = /^(analysis\.|analytics\.|label\.|cdr\.search|cdr\.export|report\.|cdr\.d3\.(analysis|location|report))/;

/** Lifecycle stages, classified from the event types the API returned (nothing is inferred beyond the type name). */
export const LIFECYCLE: Array<{ key: string; title: string; match: RegExp }> = [
  { key: "imported", title: "Imported", match: /^(file\.(received|staged|validated|scanned|finalized)|intake\.(received|hash_computed|stored|processing_started|processing_completed)|.*import)/ },
  { key: "verified", title: "Verified", match: /^(evidence\.verif|.*verified$)/ },
  { key: "analyzed", title: "Analyzed", match: /^(analysis\.|analytics\.|label\.|location\.viewed|cdr\.search|cdr\.d3\.(analysis|location))/ },
  { key: "exported", title: "Exported", match: /^(report\.exported|.*export)/ },
  { key: "released", title: "Released", match: /^file\.released$/ },
];

export function LifecycleTimeline({ events }: { events: EventView[] }) {
  return (
    <ol className="lifecycle lifecycle-compact" aria-label="Evidence lifecycle on this page" data-section="lifecycle">
      {LIFECYCLE.map((stage) => {
        const hits = events
          .filter((e) => typeof e.event_type === "string" && stage.match.test(e.event_type))
          .map((e) => e.occurred_at)
          .filter((t): t is string => typeof t === "string")
          .sort();
        return (
          <li key={stage.key} data-stage={stage.key} data-recorded={hits.length ? "true" : "false"} className={hits.length ? "recorded" : "not-recorded"}>
            <strong>{stage.title}</strong>
            {hits.length ? (
              <span className="sub" title={`first ${hits[0]}${hits.length > 1 ? ` · last ${hits[hits.length - 1]}` : ""}`}>
                {hits.length} · last {shortWhen(hits[hits.length - 1])}
              </span>
            ) : (
              <span className="sub">none recorded</span>
            )}
          </li>
        );
      })}
    </ol>
  );
}

/** One line over a list of events: how many, how many kinds, who, and the period they cover. */
export function EventSummary({ events }: { events: EventView[] }) {
  const times = events.map((e) => e.occurred_at).filter((t): t is string => typeof t === "string").sort();
  const types = new Set(events.map((e) => e.event_type)).size;
  const actors = new Set(events.map((e) => e.actor).filter(Boolean)).size;
  return (
    <p className="summary-line" data-section="event-summary">
      <strong>{events.length}</strong> event{events.length === 1 ? "" : "s"} · {types} kind{types === 1 ? "" : "s"} · {actors} actor{actors === 1 ? "" : "s"}
      {times.length > 0 && ` · ${shortWhen(times[0])} to ${shortWhen(times[times.length - 1])}`}
    </p>
  );
}

const SOURCE_KEYS: Array<[string, string]> = [
  ["source_file", "Source file"],
  ["file_name", "Source file"],
  ["evidence_id", "Evidence id"],
  ["import_id", "Import"],
  ["row_number", "Row reference"],
  ["row_ref", "Row reference"],
  ["sha256", "SHA-256"],
  ["content_sha256", "SHA-256"],
];

export function EventDetail({ event, caseId }: { event: EventView | null; caseId: string }) {
  if (!event) {
    return (
      <aside className="results-panel detail-panel" aria-label="Event details">
        <section className="results-section">
          <h3>Event details</h3>
          <p className="hint" data-section="event-detail-empty">Select an event in the table to see its details, source references and custody links.</p>
        </section>
      </aside>
    );
  }
  const details = asRecord(event.details);
  const target = asRecord(event.target);
  const correlation = asRecord(event.correlation);
  const seen = new Set<string>();
  const refs = SOURCE_KEYS.filter(([k, label]) => details[k] != null && !seen.has(label) && seen.add(label)).map(([k, label]) => [label, text(details[k])] as const);
  const evidenceRef = typeof details.evidence_id === "string" ? details.evidence_id : target.type === "file" || target.type === "evidence" ? text(target.id) : null;
  return (
    <aside className="results-panel detail-panel" aria-label="Event details">
      <section className="results-section">
        <h3>Event details</h3>
        <dl className="facts event-detail" data-section="event-detail">
          <div className="fact"><dt>Event</dt><dd>{eventName(event.event_type)} <code>{text(event.event_type)}</code> · {text(event.event_kind)}</dd></div>
          <div className="fact"><dt>Occurred</dt><dd>{eventTime(event.occurred_at)} <span className="sub">({text(event.occurred_at)})</span></dd></div>
          <div className="fact"><dt>Actor</dt><dd>{text(event.actor)} as {text(event.effective_identity)}{event.via_service ? ` via ${event.via_service}` : ""}</dd></div>
          <div className="fact"><dt>Target</dt><dd>{text(target.type)} <code>{text(target.id)}</code></dd></div>
          <div className="fact"><dt>Outcome</dt><dd>{text(event.outcome)}</dd></div>
          <div className="fact"><dt>Request</dt><dd>{text(correlation.request_id)}</dd></div>
          <div className="fact"><dt>Decision</dt><dd>{text(correlation.decision_id)}</dd></div>
          <div className="fact"><dt>Receipt</dt><dd>{text(correlation.receipt_id)}</dd></div>
          {refs.map(([label, value]) => (
            <div className="fact" key={label} data-source-ref={label}><dt>{label}</dt><dd><code className={label === "SHA-256" ? "hash" : undefined}>{value}</code></dd></div>
          ))}
          {!refs.length && <div className="fact"><dt>Source</dt><dd>no source file or row reference in this event</dd></div>}
          <div className="fact">
            <dt>Trail</dt>
            <dd>
              <a href={casePath(caseId, "custody")}>Chain of custody</a> · <a href={casePath(caseId, "audit")}>Audit events</a> · <a href={casePath(caseId, "evidence")}>Verify evidence</a>
              {evidenceRef && evidenceRef !== "–" && <div className="sub">evidence reference {evidenceRef}</div>}
            </dd>
          </div>
        </dl>
        <details>
          <summary>details (masked)</summary>
          <pre>{safeDetails(event.details)}</pre>
        </details>
      </section>
    </aside>
  );
}

export const EVENT_TYPE_PATTERN = /^[a-z][a-z0-9_.]{1,63}$/;
export const TARGET_TYPE_PATTERN = /^[a-z][a-z0-9_]{0,63}$/;
