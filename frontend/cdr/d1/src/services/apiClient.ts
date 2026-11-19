/**
 * Minimal HTTP client for the Developer 1 backend.
 * - Base URL from VITE_API_BASE_URL (include API_PREFIX if the backend uses one).
 * - Bearer token from VITE_API_TOKEN (development only; a login flow replaces this
 *   once the identity-provider contract is agreed, docs/10 #43).
 * - Errors become ApiError with the backend's {code, message, request_id}.
 */

export const API_BASE_URL = (import.meta.env.VITE_API_BASE_URL ?? "").trim().replace(/\/+$/, "");
const API_TOKEN = (import.meta.env.VITE_API_TOKEN ?? "").trim();

export class ApiError extends Error {
  constructor(
    public readonly status: number,
    public readonly code: string,
    message: string,
    public readonly requestId?: string,
  ) {
    super(message);
    this.name = "ApiError";
  }
}

async function toApiError(response: Response): Promise<ApiError> {
  const requestId = response.headers.get("x-request-id") ?? undefined;
  try {
    const body = await response.json();
    const detail = body?.detail;
    if (detail && typeof detail === "object" && !Array.isArray(detail)) {
      const where = detail.filename ? ` (${detail.filename})` : "";
      return new ApiError(response.status, detail.code ?? "ERROR", `${detail.message ?? response.statusText}${where}`,
                          detail.request_id ?? requestId);
    }
    if (Array.isArray(detail)) {  // FastAPI request validation
      const message = detail.map((d: { loc?: unknown[]; msg?: string }) =>
        `${(d.loc ?? []).slice(1).join(".")}: ${d.msg}`).join("; ");
      return new ApiError(response.status, "VALIDATION_ERROR", message, requestId);
    }
  } catch {
    // not JSON
  }
  return new ApiError(response.status, "HTTP_ERROR", `${response.status} ${response.statusText}`, requestId);
}

export async function apiRequest<T>(
  path: string,
  init: RequestInit & { json?: unknown } = {},
): Promise<T> {
  const { json, ...rest } = init;
  const headers = new Headers(rest.headers);
  if (API_TOKEN) headers.set("Authorization", `Bearer ${API_TOKEN}`);
  let body = rest.body;
  if (json !== undefined) {
    headers.set("Content-Type", "application/json");
    body = JSON.stringify(json);
  }
  let response: Response;
  try {
    response = await fetch(`${API_BASE_URL}${path}`, { ...rest, headers, body });
  } catch {
    throw new ApiError(0, "NETWORK_ERROR",
      `Cannot reach the backend at ${API_BASE_URL || "(not configured)"}. Check that it is running and CORS allows this origin.`);
  }
  if (!response.ok) throw await toApiError(response);
  return (response.status === 204 ? undefined : await response.json()) as T;
}

/** Authenticated GET returning a file (e.g. CSV export). */
export async function apiBlob(path: string): Promise<Blob> {
  const headers = new Headers();
  if (API_TOKEN) headers.set("Authorization", `Bearer ${API_TOKEN}`);
  let response: Response;
  try {
    response = await fetch(`${API_BASE_URL}${path}`, { headers });
  } catch {
    throw new ApiError(0, "NETWORK_ERROR", `Cannot reach the backend at ${API_BASE_URL || "(not configured)"}.`);
  }
  if (!response.ok) throw await toApiError(response);
  return response.blob();
}

export function errorMessage(error: unknown): string {
  if (error instanceof ApiError) {
    return error.requestId ? `${error.message} (request ${error.requestId})` : error.message;
  }
  return error instanceof Error ? error.message : String(error);
}
