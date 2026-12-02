/**
 * Integrity checks (SHA-256 re-read) of the files of a case, from the module that owns each file:
 *  - reports are stored by D3 and verified by D3 (`/api/cdr/evidence/<id>/verifications`);
 *  - imported source files are stored by D1 and verified by D1 (`/api/source-files/<id>/verify-integrity`, history from its
 *    custody log). D3 cannot read D1's stored bytes (open point OPEN-16), so it never verifies those itself.
 *
 * `useIntegrity` gives a row or a button what it needs: the last result, the history and a `verify()` that records a new run.
 */
import { useCallback, useEffect } from "react";

import { d1Api, type FetchLike } from "../../api/cdr-location/client"; // CDR-HOST: d1Api = D1 call through the host proxy in the host build
import { useApiCall } from "../../api/cdr-location/useApiCall";
import { asArray } from "./format";

export type Verification = {
  verification_id?: string;
  verified_at?: string;
  verified_by?: string;
  evidence_kind?: string;
  result?: string;
  reason?: string | null;
  expected_sha256?: string | null;
  observed_sha256?: string | null;
  size_bytes?: number | null;
  method?: string;
};

export type CheckResult = "pass" | "fail" | "unavailable" | "error";

function wrapReply(base: FetchLike): FetchLike {
  return async (url, init) => {
    const response = await base(url, init);
    if (!response.ok) return response;
    try {
      const body: unknown = await response.json();
      return new Response(JSON.stringify({ data: body }), { status: response.status, headers: { "Content-Type": "application/json" } });
    } catch {
      return new Response("not json", { status: 502 });
    }
  };
}

const wrapped = new WeakMap<FetchLike, FetchLike>();
let wrappedDefault: FetchLike | null = null;

/**
 * D1 answers with plain JSON; the D3 client expects `{ data: ... }`. This wraps successful JSON replies. The wrapper is cached per
 * fetch function so that it keeps the same identity between renders (a new function each time would restart the hooks that use it).
 */
export function asEnvelope(fetchImpl?: FetchLike): FetchLike {
  if (!fetchImpl) return (wrappedDefault ??= wrapReply((input, init) => fetch(input, init)));
  let w = wrapped.get(fetchImpl);
  if (!w) {
    w = wrapReply(fetchImpl);
    wrapped.set(fetchImpl, w);
  }
  return w;
}

type D1Event = {
  sequence_number?: number;
  event_type?: string;
  occurred_at?: string;
  actor_id?: string;
  sha256_observed?: string | null;
  details?: { expected_sha256?: string; requested_by?: string } | null;
};

/** History of an imported file: its integrity events in the D1 custody log (`integrity_verified` = intact, `integrity_failed`). */
export function d1History(data: unknown): Verification[] {
  const events = asArray<D1Event>((data as { events?: unknown } | null)?.events);
  return events
    .filter((e) => e.event_type === "integrity_verified" || e.event_type === "integrity_failed")
    .map((e) => {
      const pass = e.event_type === "integrity_verified";
      return {
        verification_id: e.sequence_number != null ? `custody #${e.sequence_number}` : undefined,
        verified_at: e.occurred_at,
        verified_by: e.details?.requested_by ?? e.actor_id,
        result: pass ? "pass" : "fail",
        reason: pass ? null : "hash_mismatch",
        expected_sha256: e.details?.expected_sha256 ?? (pass ? e.sha256_observed ?? null : null),
        observed_sha256: e.sha256_observed ?? null,
        method: "d1_rehash",
      };
    });
}

type D1Check = { intact?: boolean; expected_sha256?: string; observed_sha256?: string; verified_at?: string; custody_sequence_number?: number };

/** Result of `POST /source-files/<id>/verify-integrity`. */
export function d1Result(data: unknown): Verification {
  const d = (data ?? {}) as D1Check;
  return {
    verification_id: d.custody_sequence_number != null ? `custody #${d.custody_sequence_number}` : undefined,
    verified_at: d.verified_at,
    result: d.intact ? "pass" : "fail",
    reason: d.intact ? null : "hash_mismatch",
    expected_sha256: d.expected_sha256 ?? null,
    observed_sha256: d.observed_sha256 ?? null,
    method: "d1_rehash",
  };
}

export interface IntegrityTarget {
  /** GET: past checks. POST: a new check. */
  historyPath: string;
  verifyPath: string;
  fetchImpl?: FetchLike;
  parseHistory?: (data: unknown) => Verification[];
  parseResult?: (data: unknown) => Verification;
}

/** The target of a report (stored and verified by D3). */
export const reportTarget = (reportId: string, fetchImpl?: FetchLike): IntegrityTarget => ({
  historyPath: `/api/cdr/evidence/${encodeURIComponent(reportId)}/verifications`,
  verifyPath: `/api/cdr/evidence/${encodeURIComponent(reportId)}/verifications`,
  fetchImpl,
});

/** The target of an imported source file (stored and verified by D1). */
export const importedFileTarget = (sourceFileId: string, fetchImpl?: FetchLike): IntegrityTarget => ({
  historyPath: d1Api(`/api/source-files/${encodeURIComponent(sourceFileId)}/custody-events`), // CDR-HOST
  verifyPath: d1Api(`/api/source-files/${encodeURIComponent(sourceFileId)}/verify-integrity`),
  fetchImpl: asEnvelope(fetchImpl),
  parseHistory: d1History,
  parseResult: d1Result,
});

export function useIntegrity(target: IntegrityTarget, onResult?: (result: CheckResult) => void) {
  const { historyPath, verifyPath, fetchImpl, parseHistory, parseResult } = target;
  const history = useApiCall<unknown>(fetchImpl);
  const verify = useApiCall<unknown>(fetchImpl, 60_000);
  const { run: runHistory } = history;
  const { run: runVerify } = verify;

  const loadHistory = useCallback(() => runHistory({ method: "GET", path: historyPath }), [runHistory, historyPath]);
  useEffect(() => { void loadHistory(); }, [loadHistory]);

  const run = useCallback(async (): Promise<CheckResult> => {
    const call = await runVerify({ method: "POST", path: verifyPath, body: {} });
    let result: CheckResult = "error";
    if (call.status === "success") {
      const v = parseResult ? parseResult(call.envelope.data) : (call.envelope.data as Verification);
      result = (v.result as CheckResult) ?? "error";
      void loadHistory();
    }
    onResult?.(result);
    return result;
  }, [runVerify, verifyPath, parseResult, loadHistory, onResult]);

  const past: Verification[] | null = history.state.status === "success"
    ? (parseHistory ? parseHistory(history.state.envelope.data) : asArray<Verification>(history.state.envelope.data))
    : null;
  const result: Verification | null = verify.state.status === "success"
    ? (parseResult ? parseResult(verify.state.envelope.data) : (verify.state.envelope.data as Verification))
    : null;
  const latest = past && past.length ? past[past.length - 1] : result;
  return { history, verify, past, result, latest, run, busy: verify.state.status === "loading" };
}
