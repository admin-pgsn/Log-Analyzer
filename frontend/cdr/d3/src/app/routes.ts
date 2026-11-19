/**
 * Case-scoped routes without a router dependency (owner decision: no router in Step 9).
 *
 *   /                          -> home (case selection comes from the platform shell, C-13)
 *   /towers                    -> D3-01 tower import & master data (tower data is not case data)
 *   /cases/:caseId             -> case overview shell
 *   /cases/:caseId/map         -> D3-02 tower location map (offline map shell)
 *   /cases/:caseId/:view       -> the other Phase 1 case screens (CASE_VIEWS)
 *
 * The case id must match the backend case-id format (app.security.context.CASE_ID_PATTERN)
 * and is NOT URL-decoded, so encoded separators or traversal sequences never match.
 * A route never grants access: every case decision is made by the backend (C-09).
 * Routes never carry identifiers (MSISDN / IMEI / IMSI): those are entered in forms and sent
 * only in POST bodies.
 */

/**
 * CDR-HOST: the app is served under a URL prefix (Vite `base`, e.g. "/cdr-ui/") by the host application.
 * BASE_PATH is that prefix without the trailing slash ("" at the site root = unchanged behaviour). Every in-app href is built
 * with appPath()/casePath(); parseRoute() receives the pathname with the prefix removed (stripBase()).
 */
export const BASE_PATH: string = (import.meta.env.BASE_URL ?? "/").replace(/\/+$/, "");

/** Prefix an absolute in-app path ("/towers") with the base ("/cdr-ui/towers"). */
export function appPath(path: string): string {
  return BASE_PATH + path;
}

/** Remove the base prefix from a browser pathname ("/cdr-ui/cases/X/map" -> "/cases/X/map"). */
export function stripBase(pathname: string): string {
  if (BASE_PATH && (pathname === BASE_PATH || pathname.startsWith(BASE_PATH + "/"))) {
    return pathname.slice(BASE_PATH.length) || "/";
  }
  return pathname;
}

const CASE_ID = /^[A-Za-z0-9][A-Za-z0-9._:-]{0,63}$/;

export const CASE_VIEWS = [
  "timeline",
  "movement",
  "common-towers",
  "co-location",
  "geo-search",
  "anomalies",
  "summary",
  "reports",
  "audit",
  "custody",
  "evidence",
] as const;

export type CaseView = (typeof CASE_VIEWS)[number];

export const CASE_VIEW_TITLES: Record<CaseView | "map", string> = {
  map: "Tower location map",
  timeline: "Subscriber / device timeline",
  movement: "Movement trajectory",
  "common-towers": "Common tower analysis",
  "co-location": "Co-location",
  "geo-search": "Geographic search",
  anomalies: "Location anomalies",
  summary: "Investigation summary",
  reports: "Reports",
  audit: "Audit trail",
  custody: "Chain of custody",
  evidence: "Evidence verification",
};

export type Route =
  | { kind: "home" }
  | { kind: "towers" }
  | { kind: "case-overview"; caseId: string }
  | { kind: "case-map"; caseId: string }
  | { kind: "case-view"; caseId: string; view: CaseView }
  | { kind: "not-found" };

function isCaseView(value: string): value is CaseView {
  return (CASE_VIEWS as readonly string[]).includes(value);
}

export function parseRoute(pathname: string): Route {
  const trimmed = pathname.length > 1 && pathname.endsWith("/") ? pathname.slice(0, -1) : pathname;
  if (trimmed === "" || trimmed === "/") {
    return { kind: "home" };
  }
  if (trimmed === "/towers") {
    return { kind: "towers" };
  }
  const segments = trimmed.split("/").slice(1);
  if (segments[0] !== "cases" || segments.length < 2 || segments.length > 3) {
    return { kind: "not-found" };
  }
  const caseId = segments[1];
  if (!CASE_ID.test(caseId) || caseId.includes("..")) {
    return { kind: "not-found" };
  }
  if (segments.length === 2) {
    return { kind: "case-overview", caseId };
  }
  if (segments[2] === "map") {
    return { kind: "case-map", caseId };
  }
  return isCaseView(segments[2]) ? { kind: "case-view", caseId, view: segments[2] } : { kind: "not-found" };
}

export function casePath(caseId: string, view?: CaseView | "map"): string {
  return appPath(view ? `/cases/${caseId}/${view}` : `/cases/${caseId}`);
}
