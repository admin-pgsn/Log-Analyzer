import { useCallback, useEffect, useRef, useState, type DependencyList } from 'react'
import { errorMessage } from '../../api/cdr-search/client'

export interface ApiState<T> {
  data: T | null
  loading: boolean
  error: string | null
}

export interface UseApi<T> extends ApiState<T> {
  reload: () => Promise<void>
}

/**
 * Run `fn` whenever `deps` change (unless `enabled` is false).
 * Returns { data, loading, error, reload }. Stale responses are ignored.
 */
export function useApi<T>(fn: () => Promise<T>, deps: DependencyList, { enabled = true }: { enabled?: boolean } = {}): UseApi<T> {
  const [state, setState] = useState<ApiState<T>>({ data: null, loading: enabled, error: null })
  const seq = useRef(0)

  const run = useCallback(() => {
    const id = ++seq.current
    setState((s) => ({ ...s, loading: true, error: null }))
    return fn()
      .then((data) => { if (id === seq.current) setState({ data, loading: false, error: null }) })
      .catch((err: unknown) => { if (id === seq.current) setState({ data: null, loading: false, error: errorMessage(err) }) })
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, deps)

  useEffect(() => {
    if (!enabled) { setState({ data: null, loading: false, error: null }); return }
    void run()
  }, [run, enabled])

  return { ...state, reload: run }
}
