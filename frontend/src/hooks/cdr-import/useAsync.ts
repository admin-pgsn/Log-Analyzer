import { useEffect, useState } from "react";

import { errorMessage } from "../../api/cdr-import/apiClient";

export interface AsyncState<T> {
  data: T | undefined;
  loading: boolean;
  error: string | null;
}

/** Runs `load` when `deps` change; ignores results from stale calls. */
export function useAsync<T>(load: () => Promise<T>, deps: unknown[]): AsyncState<T> {
  const [state, setState] = useState<AsyncState<T>>({ data: undefined, loading: true, error: null });
  useEffect(() => {
    let active = true;
    setState((s) => ({ ...s, loading: true, error: null }));
    load()
      .then((data) => active && setState({ data, loading: false, error: null }))
      .catch((err: unknown) =>
        active && setState({ data: undefined, loading: false, error: errorMessage(err) }));
    return () => {
      active = false;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, deps);
  return state;
}
