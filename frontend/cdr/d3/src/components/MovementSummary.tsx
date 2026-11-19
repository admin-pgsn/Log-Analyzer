/**
 * Movement summary from the movement API result: towers visited, time span, straight-line distance and segments.
 * Rapid-location / impossible-travel warnings are shown ONLY when the API returns them (a `warnings` list on the result
 * or a rapid/impossible flag on a segment); nothing is calculated here, and no speed is derived.
 */
import { asArray, asRecord, duration, text } from "./format";

type Stay = { site_key?: string; site_name?: string | null; first_seen?: string; last_seen?: string; event_count?: number };
type Segment = { from_stay?: number; to_stay?: number; elapsed_seconds?: number; straight_line_distance_m?: number; same_site?: boolean; uncertain?: boolean };
export type MovementLike = { stays?: unknown; segments?: unknown; warnings?: unknown };

/** Warning texts supplied by the API (strings, or objects with a message). */
export function apiWarnings(data: MovementLike | null | undefined): string[] {
  if (!data) return [];
  const out: string[] = [];
  for (const w of asArray<unknown>(data.warnings)) {
    if (typeof w === "string" && w) out.push(w);
    else {
      const message = asRecord(w).message;
      if (typeof message === "string" && message) out.push(message);
    }
  }
  asArray<Record<string, unknown>>(data.segments).forEach((g, i) => {
    for (const [key, value] of Object.entries(asRecord(g))) {
      if (/impossible|rapid/i.test(key) && value) {
        out.push(`Segment ${text(g.from_stay ?? i)} → ${text(g.to_stay ?? i + 1)}: ${key.replace(/_/g, " ")}`);
      }
    }
  });
  return out;
}

export function MovementSummary({ data }: { data: MovementLike | null | undefined }) {
  const stays = asArray<Stay>(data?.stays);
  const segments = asArray<Segment>(data?.segments);
  const visited = new Set(stays.map((s) => s.site_key ?? s.site_name ?? "")).size;
  const starts = stays.map((s) => Date.parse(s.first_seen ?? "")).filter(Number.isFinite);
  const ends = stays.map((s) => Date.parse(s.last_seen ?? "")).filter(Number.isFinite);
  const span = starts.length && ends.length ? (Math.max(...ends) - Math.min(...starts)) / 1000 : null;
  const metres = segments.reduce((sum, g) => sum + (typeof g.straight_line_distance_m === "number" ? g.straight_line_distance_m : 0), 0);
  const uncertain = segments.filter((g) => g.uncertain).length;
  const warnings = apiWarnings(data);
  return (
    <div className="movement-summary" data-section="movement-summary">
      <dl className="facts">
        <div className="fact"><dt>Towers visited</dt><dd>{visited}</dd></div>
        <div className="fact"><dt>Movement segments</dt><dd>{segments.length}{uncertain ? ` (${uncertain} uncertain)` : ""}</dd></div>
        <div className="fact"><dt>Duration (first to last seen)</dt><dd>{span === null ? "–" : duration(span)}</dd></div>
        <div className="fact"><dt>Distance</dt><dd>{segments.length ? `${(metres / 1000).toFixed(2)} km in total, straight lines` : "–"}</dd></div>
      </dl>
      {warnings.length > 0 && (
        <ul className="movement-warnings" role="alert" data-section="movement-warnings">
          {warnings.map((w, i) => <li key={i}>{w}</li>)}
        </ul>
      )}
    </div>
  );
}
