/** Display helpers. Values are shown as returned; nothing is inferred or fabricated. */

export function asArray<T>(value: unknown): T[] {
  return Array.isArray(value) ? (value as T[]) : [];
}

export function asRecord(value: unknown): Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : {};
}

/** Rule identifiers such as "d3-location-v1" are shown without the internal module prefix ("location-v1"). */
export function ruleLabel(value: unknown): string {
  return text(value).replace(/^d3-/i, "");
}

export function text(value: unknown): string {
  if (value === null || value === undefined || value === "") return "–";
  if (typeof value === "boolean") return value ? "yes" : "no";
  if (typeof value === "number" || typeof value === "string") return String(value);
  return "–";
}

/** Why a record could not be placed on the map, in words (the API sends a code). */
export function unlocatedReason(code: string): string {
  const known: Record<string, string> = {
    no_tower_match: "tower not found in the tower file",
    raw_cell_only: "only a raw cell id, no tower details",
    no_cell_data: "no cell data in the record",
    no_coordinates: "the tower has no coordinates",
  };
  return known[code] ?? code.replace(/_/g, " ");
}

/** Statuses where the cell exists but does not describe the number that was asked for. */
export const NOT_ATTRIBUTED = new Set(["not_attributed", "attribution_unresolved"]);

/** Location of one event in words. "Not located" only when no place could be found; a cell that belongs to the other party (or whose
 *  owner the source does not say) is "not attributed", so the reader does not think a location is missing. */
export function locationStatusLabel(status: unknown): string {
  if (status === "located") return "Located";
  if (status === "not_attributed") return "Not attributed to this number";
  if (status === "attribution_unresolved") return "Not attributed (cell owner not stated)";
  return "Not located";
}

/** A server instant shown to the minute in the viewer's time zone (e.g. "17 Nov 2026, 22:46 IST"). */
export function generatedAt(value: unknown): string {
  if (typeof value !== "string") return text(value);
  const d = new Date(value);
  if (Number.isNaN(d.getTime())) return text(value);
  return new Intl.DateTimeFormat("en-IN", {
    day: "2-digit", month: "short", year: "numeric", hour: "2-digit", minute: "2-digit", hour12: false, timeZoneName: "short",
  }).format(d);
}

/** An event time to the second (seconds matter for call records), in the viewer's time zone. */
export function eventTime(value: unknown): string {
  if (typeof value !== "string") return text(value);
  const d = new Date(value);
  if (Number.isNaN(d.getTime())) return text(value);
  return new Intl.DateTimeFormat("en-IN", {
    day: "2-digit", month: "short", year: "numeric", hour: "2-digit", minute: "2-digit", second: "2-digit", hour12: false, timeZoneName: "short",
  }).format(d);
}

/** A long reference (a UUID) is shortened for display; the full value stays in the details. */
export function shortRef(value: unknown): string {
  const s = text(value);
  return isUuid(s) ? s.slice(0, 8) : s;
}

/** A file size in plain units (340 KB, 1.2 MB). */
export function fileSize(bytes: unknown): string {
  if (typeof bytes !== "number" || !Number.isFinite(bytes)) return "–";
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${Math.round(bytes / 1024)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}

/** Dates in tables: to the minute, in the viewer's time zone. */
export const shortWhen = generatedAt;

/** Plain words for the status of a tower import batch (the API sends a code). */
export function batchStatusText(status: string | undefined, validateOnly?: boolean): string {
  const words: Record<string, string> = {
    awaiting_release: "PENDING REVIEW (awaiting_release)",
    validating: "Validating",
    validated_only: "Checked only, nothing imported",
    processing: "Processing",
    completed: "Completed",
    partially_completed: "Partly imported (some rows rejected)",
    failed: "Failed",
    rejected_duplicate: "Rejected: this file was already imported",
    rejected_content: "Rejected: the file content did not pass the checks",
  };
  const base = status ? words[status] ?? status.replace(/_/g, " ") : "–";
  return validateOnly && status !== "validated_only" ? `${base} (check only)` : base;
}

/** The counts of a batch as one short phrase: "4 rows · 4 added · 3 rejected". */
export function batchCountsText(counts?: Record<string, number | null>): string {
  if (!counts) return "–";
  const n = (k: string) => (typeof counts[k] === "number" ? (counts[k] as number) : 0);
  const parts = [
    typeof counts.total === "number" ? `${counts.total} row${counts.total === 1 ? "" : "s"}` : null,
    n("new_versions") > 0 ? `${n("new_versions")} added` : null,
    n("closed_versions") > 0 ? `${n("closed_versions")} replaced` : null,
    n("unchanged") > 0 ? `${n("unchanged")} unchanged` : null,
    n("rejected") > 0 ? `${n("rejected")} rejected` : null,
    n("warnings") > 0 ? `${n("warnings")} with warnings` : null,
  ].filter((v): v is string => v !== null);
  return parts.length ? parts.join(" · ") : "–";
}

export function coords(lat: unknown, lon: unknown): string {
  return typeof lat === "number" && typeof lon === "number"
    ? `${lat.toFixed(5)}, ${lon.toFixed(5)}`
    : "no coordinates";
}

export function distance(metres: unknown): string {
  return typeof metres === "number" ? `${(metres / 1000).toFixed(2)} km (straight line)` : "–";
}

export function duration(seconds: unknown): string {
  if (typeof seconds !== "number" || !Number.isFinite(seconds)) return "–";
  const s = Math.max(0, Math.round(seconds));
  const h = Math.floor(s / 3600);
  const m = Math.floor((s % 3600) / 60);
  const rest = s % 60;
  return [h ? `${h} h` : "", m ? `${m} min` : "", `${rest} s`].filter(Boolean).join(" ");
}

export function counts(value: unknown): Array<[string, number]> {
  return Object.entries(asRecord(value)).filter((entry): entry is [string, number] => typeof entry[1] === "number");
}

const UUID = /^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$/;

export function isUuid(value: unknown): value is string {
  return typeof value === "string" && UUID.test(value);
}

/** Reference format used by the backend for evidence / target ids (REF pattern). */
const REF = /^[A-Za-z0-9._:-]{1,128}$/;

export function isRef(value: string): boolean {
  return REF.test(value) && !value.includes("..");
}
