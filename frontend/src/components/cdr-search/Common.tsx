import type { ReactNode } from 'react'
import { FileSearch, type LucideIcon } from 'lucide-react'
import { useEvidence } from '../../state/cdr-search/EvidenceContext'
import { fmtNumber, tzLabel } from '../../lib/cdr-search/format'
import type { Params } from '../../types/cdr-search/types'

export function PageHeader({ title, description, children }: { title: ReactNode; description?: ReactNode; children?: ReactNode }) {
  return (
    <header className="page-header">
      <div>
        <h1>{title}</h1>
        {description && <p className="muted">{description}</p>}
      </div>
      {children && <div className="row">{children}</div>}
    </header>
  )
}

export function StatCard({ label, value, hint }: { label: ReactNode; value?: ReactNode; hint?: ReactNode }) {
  return (
    <div className="stat">
      <div className="stat-label">{label}</div>
      <div className="stat-value">{typeof value === 'number' ? fmtNumber(value) : value ?? '—'}</div>
      {hint && <div className="stat-hint muted">{hint}</div>}
    </div>
  )
}

export function Card({ title, actions, children, className = '' }: { title?: ReactNode; actions?: ReactNode; children?: ReactNode; className?: string }) {
  return (
    <section className={`card ${className}`}>
      {(title || actions) && (
        <header className="card-head">
          {title && <h2>{title}</h2>}
          {actions}
        </header>
      )}
      {children}
    </section>
  )
}

interface EvidenceButtonProps {
  recordIds?: string[]
  count?: number
  title?: string
  label?: ReactNode
  filters?: Params
}

/** Button that opens the supporting CDR records of a finding. */
export function EvidenceButton({ recordIds, count, title, label, filters }: EvidenceButtonProps) {
  const open = useEvidence()
  const n = count ?? recordIds?.length ?? 0
  if (!n && !filters) return <span className="muted">—</span>
  return (
    <button className="btn btn-sm btn-link" onClick={() => open({ title, recordIds, filters,
      truncatedNote: recordIds && count != null && count > recordIds.length ? `The analysis returned ${recordIds.length} of ${count} record ids.` : '' })}>
      <FileSearch size={13} aria-hidden="true" /> {label || `${fmtNumber(n)} record${n === 1 ? '' : 's'}`}
    </button>
  )
}

export function Field({ label, children, hint }: { label: ReactNode; children?: ReactNode; hint?: ReactNode }) {
  return (
    <label className="field">
      <span className="field-label">{label}</span>
      {children}
      {hint && <span className="field-hint muted">{hint}</span>}
    </label>
  )
}

export interface DateRangeValue {
  start_date?: string
  end_date?: string
}

/** Date range inputs bound to {start_date, end_date}. */
export function DateRange<T extends DateRangeValue>({ value, onChange }: { value: T; onChange: (next: T) => void }) {
  return (
    <>
      <Field label={`From (${tzLabel()})`}>
        <input type="date" value={value.start_date || ''} onChange={(e) => onChange({ ...value, start_date: e.target.value })} />
      </Field>
      <Field label={`To (${tzLabel()})`}>
        <input type="date" value={value.end_date || ''} onChange={(e) => onChange({ ...value, end_date: e.target.value })} />
      </Field>
    </>
  )
}

export function Disclaimer({ children }: { children?: ReactNode }) {
  return <p className="disclaimer" role="note">{children}</p>
}

/** KPI card: icon, label and value. The label's parent holds the value (screen readers read them together). */
export function KpiCard({ icon: Icon, label, value, hint }: { icon?: LucideIcon; label: ReactNode; value?: ReactNode; hint?: ReactNode }) {
  return (
    <div className="stat kpi">
      <div className="kpi-icon" aria-hidden="true">{Icon && <Icon size={20} />}</div>
      <div>
        <div className="stat-label">{label}</div>
        <div className="stat-value">{typeof value === 'number' ? fmtNumber(value) : value ?? '—'}</div>
        {hint && <div className="stat-hint muted">{hint}</div>}
      </div>
    </div>
  )
}

/** Percentage share as a bar plus number; null total = no share shown. */
export function ShareBar({ value, total }: { value?: number | null; total?: number | null }) {
  if (!total) return <span className="muted">—</span>
  const pct = (100 * (value || 0)) / total
  return (
    <div className="share" title={`${fmtNumber(value || 0)} of ${fmtNumber(total)}`}>
      <div className="share-bar" aria-hidden="true"><span style={{ width: `${Math.min(100, pct)}%` }} /></div>
      <span className="share-pct">{pct.toFixed(1)}%</span>
    </div>
  )
}
