/** Source-timezone helpers for the import wizard (India migration).
 *
 * The deployment profile PROPOSES a zone (GET /meta/import-options -> default_source_timezone);
 * a zone is only applied after the analyst confirms it, and any change clears that confirmation.
 */

/** Built-in zone used only when the API gives no proposal (legacy Nepal behaviour). */
export const FALLBACK_SOURCE_TIMEZONE = "Asia/Kathmandu";

const ZONE_NAMES: Record<string, string> = {
  "Asia/Kolkata": "India time",
  "Asia/Calcutta": "India time",
  "Asia/Kathmandu": "Nepal time",
};

/** "UTC+05:30" for a zone, from the browser's tz data; "" when the zone is unknown. */
export function utcOffsetLabel(zone: string, at: Date = new Date(2026, 0, 1)): string {
  try {
    const parts = new Intl.DateTimeFormat("en-US", { timeZone: zone, timeZoneName: "longOffset" })
      .formatToParts(at);
    const raw = parts.find((p) => p.type === "timeZoneName")?.value ?? "";
    const match = /^GMT(?:([+-])(\d{1,2})(?::(\d{2}))?)?$/.exec(raw);
    if (!match) return "";
    if (!match[1]) return "UTC+00:00";
    return `UTC${match[1]}${match[2].padStart(2, "0")}:${match[3] ?? "00"}`;
  } catch {
    return "";
  }
}

export interface ZoneDescription {
  zone: string;
  /** Human name, e.g. "India time"; the IANA name for other zones. */
  name: string;
  /** e.g. "India time (Asia/Kolkata, UTC+05:30)" */
  title: string;
}

export function describeZone(zone: string): ZoneDescription {
  const name = ZONE_NAMES[zone] ?? zone;
  const offset = utcOffsetLabel(zone);
  return { zone, name, title: ZONE_NAMES[zone] ? `${name} (${zone}${offset ? `, ${offset}` : ""})` : (offset ? `${zone} (${offset})` : zone) };
}

/** Message shown after the analyst changes the zone; it always says the confirmation was cleared. */
export function zoneChangeNotice(previous: string, next: string, wasConfirmed: boolean): string | null {
  if (previous === next) return null;
  const to = next || "no zone";
  const offsetNote = next && utcOffsetLabel(next) ? ` (${utcOffsetLabel(next)})` : "";
  if (!next) {
    return `Source timezone cleared${wasConfirmed ? `; your confirmation of ${previous} was cleared` : ""}. `
      + "Timestamps without an offset cannot be processed until you choose and confirm a zone.";
  }
  return wasConfirmed
    ? `Timezone changed from ${previous} to ${to}${offsetNote}. Your earlier confirmation of ${previous} was cleared: `
      + `confirm ${to} before processing.`
    : `Timezone changed to ${to}${offsetNote}. It is not applied until you confirm it.`;
}
