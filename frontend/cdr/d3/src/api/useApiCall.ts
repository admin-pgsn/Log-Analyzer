import { useCallback, useEffect, useRef, useState } from "react";

import type { FetchLike } from "./client";
import { callJson, type ApiFailure, type ApiRequest, type Envelope } from "./request";

export type CallState<T> =
  | { status: "idle" }
  | { status: "loading" }
  | { status: "success"; envelope: Envelope<T>; httpStatus: number }
  | { status: "error"; failure: ApiFailure };

/**
 * One API call with explicit idle / loading / success / error states. Only the latest call's
 * result is applied; results arriving after unmount are dropped. Nothing is cached or stored.
 */
export function useApiCall<T>(fetchImpl?: FetchLike, timeoutMs?: number) {
  const [state, setState] = useState<CallState<T>>({ status: "idle" });
  const latest = useRef(0);
  const mounted = useRef(true);

  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
    };
  }, []);

  const run = useCallback(
    async (request: ApiRequest): Promise<CallState<T>> => {
      const id = ++latest.current;
      setState({ status: "loading" });
      const result = await callJson<T>(request, fetchImpl, timeoutMs);
      const next: CallState<T> = result.ok
        ? { status: "success", envelope: result.envelope, httpStatus: result.status }
        : { status: "error", failure: result.failure };
      if (mounted.current && id === latest.current) setState(next);
      return next;
    },
    [fetchImpl, timeoutMs],
  );

  const reset = useCallback(() => {
    latest.current++;
    setState({ status: "idle" });
  }, []);

  return { state, run, reset };
}
