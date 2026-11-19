import type { ReactNode } from 'react'
import { AlertTriangle, Inbox, Loader2 } from 'lucide-react'

export function Loading({ label = 'Loading…' }: { label?: string }) {
  return (
    <div className="state" role="status" aria-live="polite">
      <Loader2 className="spin" size={20} aria-hidden="true" /> {label}
    </div>
  )
}

export function ErrorState({ message, onRetry }: { message: ReactNode; onRetry?: () => void }) {
  return (
    <div className="state state-error" role="alert">
      <AlertTriangle size={20} aria-hidden="true" />
      <span>{message}</span>
      {onRetry && <button className="btn btn-sm" onClick={onRetry}>Retry</button>}
    </div>
  )
}

export function EmptyState({ title = 'No results', children }: { title?: ReactNode; children?: ReactNode }) {
  return (
    <div className="state state-empty">
      <Inbox size={20} aria-hidden="true" />
      <div><strong>{title}</strong>{children && <div className="muted">{children}</div>}</div>
    </div>
  )
}

interface DataStateProps<T> {
  loading?: boolean
  error?: string | null
  data?: T | null
  isEmpty?: (data: T) => boolean
  emptyTitle?: ReactNode
  emptyText?: ReactNode
  onRetry?: () => void
  children: (data: T) => ReactNode
}

/** Renders loading / error / empty states, otherwise children(data). */
export function DataState<T>({ loading, error, data, isEmpty, emptyTitle, emptyText, onRetry, children }: DataStateProps<T>) {
  if (loading && !data) return <Loading />
  if (error) return <ErrorState message={error} onRetry={onRetry} />
  if (!data) return null
  if (isEmpty && isEmpty(data)) return <EmptyState title={emptyTitle}>{emptyText}</EmptyState>
  return <>{children(data)}</>
}

export function NeedCase() {
  return <EmptyState title="No case selected">Select a case in the top bar. Cases appear once CDR data has been imported.</EmptyState>
}

export function Notes({ notes }: { notes?: string[] | null }) {
  if (!notes?.length) return null
  return (
    <ul className="notes">
      {notes.map((n) => <li key={n}>{n}</li>)}
    </ul>
  )
}
