/**
 * Suggestions for the number boxes: the case's most active numbers with their record counts.
 *
 * The list comes from the analysis service's "most active numbers" call, which the single-port gateway serves under the
 * same origin (`/api/cdr/analytics/top-contacts`). It is only a convenience: when that call is not available (this module
 * on its own, a test, a failure) there are simply no suggestions and typing works as before. Nothing here is sent to
 * the location API, and no identifier is stored or logged.
 */
import { useEffect, useState } from "react";

import { d2Api } from "../../api/cdr-location/client"; // CDR-HOST: D2 call goes through the host proxy in the host build

export type ActiveNumber = { number: string; count: number };

/** Read the suggestions out of the service's answer (anything unexpected gives no suggestions). */
export function suggestionsFromResponse(body: unknown, limit = 10): ActiveNumber[] {
  const contacts = (body as { contacts?: unknown } | null)?.contacts;
  if (!Array.isArray(contacts)) return [];
  const out: ActiveNumber[] = [];
  for (const c of contacts) {
    const row = c as { contact_number?: unknown; total_count?: unknown };
    if (typeof row.contact_number === "string" && row.contact_number && typeof row.total_count === "number") {
      out.push({ number: row.contact_number, count: row.total_count });
    }
  }
  return out.slice(0, limit);
}

export function useActiveNumbers(caseId: string, limit = 10): ActiveNumber[] {
  const [items, setItems] = useState<ActiveNumber[]>([]);
  useEffect(() => {
    setItems([]);
    if (!caseId || typeof fetch !== "function" || (import.meta.env as Record<string, unknown>).MODE === "test") return undefined;
    let live = true;
    const url = d2Api(`/api/cdr/analytics/top-contacts?case_id=${encodeURIComponent(caseId)}&limit=${limit}`);
    void fetch(url, { credentials: "same-origin" })
      .then((r) => (r.ok ? r.json() : null))
      .then((body) => {
        if (live) setItems(suggestionsFromResponse(body, limit));
      })
      .catch(() => undefined);
    return () => {
      live = false;
    };
  }, [caseId, limit]);
  return items;
}
