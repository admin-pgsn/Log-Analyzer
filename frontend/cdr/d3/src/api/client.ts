/**
 * Minimal same-origin API client (Phase 0 Step 9, extended in Phase 1).
 *
 * - Only relative `/api/...` paths (same origin; the dev server proxies them to 127.0.0.1:8000).
 * - Never adds a credential header: there is no session credential (the platform session
 *   contract is not agreed - M-02, C-10 / C-13). Protected calls therefore return 401 until
 *   the platform shell provides the session; every screen handles that state.
 * - No caching, no redirects, a time limit.
 * - Identifiers (MSISDN / IMEI / IMSI) travel only in POST JSON bodies (`apiPost`), never in
 *   the path or query string.
 */

export type FetchLike = (input: string, init: RequestInit) => Promise<Response>;

export const DEFAULT_TIMEOUT_MS = 5000;
/**
 * Case analysis and location queries run server-side over the case records (the same work as
 * creating a finding, which already uses 60 s); they may exceed the 5 s default on real volumes.
 */
export const ANALYSIS_TIMEOUT_MS = 60_000;

export type RequestOptions = { fetchImpl?: FetchLike; timeoutMs?: number; accept?: string };

const MEDIA_TYPE = /^[a-z]+\/[a-z0-9.+-]+$/;

/**
 * CDR-HOST: in the host-application build (VITE_CDR_PROXY=1) the two calls that are NOT native D3 paths go through the host's
 * proxy: D2's analysis API (/api/cdr/<x> -> /api/cdr/proxy/d2/<x>) and D1's API (/api/<x> -> /api/cdr/proxy/d1/<x>).
 * Everything else (/api/cdr/cases|d3|towers|evidence) is already the native, proxied-unchanged path.
 */
export const CDR_PROXY: boolean = (import.meta.env as Record<string, unknown>).VITE_CDR_PROXY === "1";

/** A D2 analysis-API path (/api/cdr/<x>) as the browser must call it. */
export function d2Api(path: string): string {
  return CDR_PROXY && path.startsWith("/api/cdr/") ? "/api/cdr/proxy/d2/" + path.slice("/api/cdr/".length) : path;
}

/** A D1 backend path written as /api/<x> (the old gateway removed "/api") as the browser must call it. */
export function d1Api(path: string): string {
  return CDR_PROXY && path.startsWith("/api/") ? "/api/cdr/proxy/d1/" + path.slice("/api/".length) : path;
}

export function assertApiPath(path: string): void {
  if (!path.startsWith("/api/") || path.includes("//") || path.includes("..")) {
    throw new Error("only same-origin /api/ paths are allowed");
  }
}

async function send(
  path: string,
  init: { method: "GET" | "POST"; headers: Record<string, string>; body?: BodyInit },
  options: RequestOptions,
): Promise<Response> {
  assertApiPath(path);
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), options.timeoutMs ?? DEFAULT_TIMEOUT_MS);
  try {
    const doFetch: FetchLike = options.fetchImpl ?? ((input, req) => fetch(input, req));
    return await doFetch(path, {
      method: init.method,
      headers: init.headers,
      ...(init.body !== undefined ? { body: init.body } : {}),
      credentials: "same-origin",
      cache: "no-store",
      redirect: "error",
      signal: controller.signal,
    });
  } finally {
    clearTimeout(timer);
  }
}

function acceptOf(options: RequestOptions): string {
  const accept = options.accept ?? "application/json";
  if (!MEDIA_TYPE.test(accept) && accept !== "*/*") {
    throw new Error("invalid Accept media type");
  }
  return accept;
}

export async function apiGet(path: string, options: RequestOptions = {}): Promise<Response> {
  return send(path, { method: "GET", headers: { Accept: acceptOf(options) } }, options);
}

/** POST with a JSON body (the only place identifiers may be sent). */
export async function apiPost(
  path: string,
  body: unknown,
  options: RequestOptions = {},
): Promise<Response> {
  return send(
    path,
    {
      method: "POST",
      headers: { Accept: acceptOf(options), "Content-Type": "application/json" },
      body: JSON.stringify(body ?? {}),
    },
    options,
  );
}

/** POST with a raw body of the given media type (tower CSV upload: `text/csv`). */
export async function apiPostRaw(
  path: string,
  body: Blob | string,
  contentType: string,
  options: RequestOptions = {},
): Promise<Response> {
  if (!MEDIA_TYPE.test(contentType)) {
    throw new Error("invalid Content-Type media type");
  }
  return send(
    path,
    {
      method: "POST",
      headers: { Accept: acceptOf(options), "Content-Type": contentType },
      body,
    },
    options,
  );
}
