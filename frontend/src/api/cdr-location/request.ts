/**
 * Typed calls on top of the same-origin client with a FIXED error model.
 *
 * The API error envelope is `{error: {code, message, details: [{field?, issue}], request_id}}`.
 * The UI never shows the server message or any submitted value: it shows a fixed text per HTTP
 * status, plus issue codes / field paths only when they look like fixed machine codes.
 */
import { apiGet, apiPost, apiPostRaw, type FetchLike, type RequestOptions } from "./client";

export type Page = { limit: number; next_cursor: string | null };

export type Meta = {
  case_id?: string | null;
  generated_at?: string;
  location_precision?: string;
  notice?: string;
  disclaimer?: string;
  [key: string]: unknown;
};

export type Envelope<T> = { data: T; page?: Page; meta?: Meta };

export type FailureKind =
  | "unauthenticated"
  | "forbidden"
  | "not-found"
  | "conflict"
  | "too-large"
  | "unsupported"
  | "unprocessable"
  | "invalid"
  | "unavailable"
  | "timeout"
  | "network"
  | "bad-response"
  | "unexpected";

export type ApiFailure = {
  kind: FailureKind;
  status: number | null;
  issues: string[];
  requestId: string | null;
  /** Fixed machine error code from the envelope (e.g. CASE_ACCESS_DENIED), when present. */
  code?: string | null;
};

export type ApiResult<T> = { ok: true; status: number; envelope: Envelope<T> } | { ok: false; failure: ApiFailure };

export const FAILURE_TEXT: Record<FailureKind, string> = {
  unauthenticated:
    "Session unavailable – platform session contract pending. The request was not authorised.",
  forbidden: "Not permitted.",
  "not-found": "Not found, or not accessible.",
  conflict: "The request conflicts with the current state.",
  "too-large": "The file is too large.",
  unsupported: "Unsupported media type.",
  unprocessable: "The request was rejected (processing limit or content rules).",
  invalid: "The request is invalid.",
  unavailable: "Service unavailable.",
  timeout: "The request timed out.",
  network: "Network error – the API could not be reached.",
  "bad-response": "Unexpected response from the API.",
  unexpected: "Unexpected error.",
};

const ISSUE_CODE = /^[a-z][a-z0-9_]{0,63}$/;
const FIELD_PATH = /^[A-Za-z_][A-Za-z0-9_.]{0,63}$/;
const REQUEST_ID = /^[A-Za-z0-9-]{1,64}$/;
const ERROR_CODE = /^[A-Z][A-Z0-9_]{0,63}$/;

export function kindOfStatus(status: number): FailureKind {
  switch (status) {
    case 400:
      return "invalid";
    case 401:
      return "unauthenticated";
    case 403:
      return "forbidden";
    case 404:
      return "not-found";
    case 409:
      return "conflict";
    case 413:
      return "too-large";
    case 415:
      return "unsupported";
    case 422:
      return "unprocessable";
    case 502:
    case 503:
    case 504:
      return "unavailable";
    default:
      return "unexpected";
  }
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

/** Only fixed codes and field paths are kept; free text (which could echo input) is dropped. */
export function safeIssues(body: unknown): { issues: string[]; requestId: string | null; code: string | null } {
  const error = isRecord(body) && isRecord(body.error) ? body.error : null;
  const issues: string[] = [];
  if (error && Array.isArray(error.details)) {
    for (const detail of error.details.slice(0, 10)) {
      if (!isRecord(detail)) continue;
      const issue = typeof detail.issue === "string" && ISSUE_CODE.test(detail.issue) ? detail.issue : null;
      const field = typeof detail.field === "string" && FIELD_PATH.test(detail.field) ? detail.field : null;
      if (issue || field) issues.push([field, issue].filter(Boolean).join(": "));
    }
  }
  const requestId =
    error && typeof error.request_id === "string" && REQUEST_ID.test(error.request_id)
      ? error.request_id
      : null;
  const code = error && typeof error.code === "string" && ERROR_CODE.test(error.code) ? error.code : null;
  return { issues, requestId, code };
}

function thrownFailure(error: unknown): ApiFailure {
  // fetch rejects with TypeError on network failure and AbortError on our time limit; anything
  // else (e.g. a refused path) is unexpected.
  const name = error instanceof Error || error instanceof DOMException ? error.name : "";
  const kind: FailureKind =
    name === "AbortError" ? "timeout" : name === "TypeError" ? "network" : "unexpected";
  return { kind, status: null, issues: [], requestId: null };
}

async function failureOf(response: Response): Promise<ApiFailure> {
  let body: unknown = null;
  try {
    body = await response.json();
  } catch {
    body = null;
  }
  return { kind: kindOfStatus(response.status), status: response.status, ...safeIssues(body) };
}

async function toResult<T>(response: Response): Promise<ApiResult<T>> {
  if (!response.ok) {
    return { ok: false, failure: await failureOf(response) };
  }
  try {
    const body: unknown = await response.json();
    if (!isRecord(body) || !("data" in body)) throw new Error("no envelope");
    return { ok: true, status: response.status, envelope: body as Envelope<T> };
  } catch {
    return { ok: false, failure: { kind: "bad-response", status: response.status, issues: [], requestId: null } };
  }
}

export type ApiRequest =
  | { method: "GET"; path: string }
  | { method: "POST"; path: string; body: unknown }
  | { method: "POST-RAW"; path: string; body: Blob | string; contentType: string };

async function dispatch(request: ApiRequest, options: RequestOptions): Promise<Response> {
  switch (request.method) {
    case "GET":
      return apiGet(request.path, options);
    case "POST":
      return apiPost(request.path, request.body, options);
    case "POST-RAW":
      return apiPostRaw(request.path, request.body, request.contentType, options);
  }
}

export async function callJson<T>(
  request: ApiRequest,
  fetchImpl?: FetchLike,
  timeoutMs?: number,
): Promise<ApiResult<T>> {
  let response: Response;
  try {
    response = await dispatch(request, { fetchImpl, timeoutMs });
  } catch (error) {
    return { ok: false, failure: thrownFailure(error) };
  }
  return toResult<T>(response);
}

/** For binary results (report export): the body as a Blob plus the response headers. */
export async function callBlob(
  request: ApiRequest,
  fetchImpl?: FetchLike,
  timeoutMs?: number,
): Promise<{ ok: true; blob: Blob; contentType: string | null; filename: string | null } | { ok: false; failure: ApiFailure }> {
  let response: Response;
  try {
    response = await dispatch(request, { fetchImpl, timeoutMs, accept: "*/*" });
  } catch (error) {
    return { ok: false, failure: thrownFailure(error) };
  }
  if (!response.ok) {
    return { ok: false, failure: await failureOf(response) };
  }
  try {
    return { ok: true, blob: await response.blob(), contentType: response.headers.get("Content-Type"), filename: savedName(response.headers.get("Content-Disposition")) };
  } catch {
    return { ok: false, failure: { kind: "bad-response", status: response.status, issues: [], requestId: null } };
  }
}

/** Path segment for ids that come from the server or a validated form field. */
export function seg(value: string): string {
  return encodeURIComponent(value);
}

export function casePrefix(caseId: string): string {
  return `/api/cdr/cases/${seg(caseId)}`;
}

export function query(params: Record<string, string | number | boolean | null | undefined>): string {
  const parts: string[] = [];
  for (const [key, value] of Object.entries(params)) {
    if (value === null || value === undefined || value === "") continue;
    parts.push(`${encodeURIComponent(key)}=${encodeURIComponent(String(value))}`);
  }
  return parts.length ? `?${parts.join("&")}` : "";
}

/** The file name the server gave the download (Content-Disposition), e.g. KH-2026-0007-CDRL-0001-v1.pdf; null when none. */
function savedName(header: string | null): string | null {
  const match = /filename\*?=(?:UTF-8'')?"?([^";]+)"?/i.exec(header ?? "");
  if (!match) return null;
  try {
    return decodeURIComponent(match[1]);
  } catch {
    return null;
  }
}
