import { useState, type ChangeEvent } from 'react'
import { AlertOctagon, AlertTriangle, Info, RefreshCw, ShieldCheck, type LucideIcon } from 'lucide-react'
import { api } from '../../api/cdr-search/client'
import { Card, DateRange, Disclaimer, EvidenceButton, Field, PageHeader } from '../../components/cdr-search/Common'
import { DataState, NeedCase } from '../../components/cdr-search/DataState'
import { NumberInput, useActiveNumbers } from '../../components/cdr-search/NumberPicker'
import { useCase } from '../../state/cdr-search/CaseContext'
import { useApi } from '../../hooks/cdr-search/useApi'
import { fmtDateTime } from '../../lib/cdr-search/format'
import type { AnomaliesResponse } from '../../types/cdr-search/types'

const SEV_ICON: Record<string, LucideIcon> = { high: AlertOctagon, medium: AlertTriangle, low: Info }
const SEV_ORDER: Record<string, number> = { high: 0, medium: 1, low: 2 }

/** Severity always shown as icon + text (never colour alone). */
export function SeverityBadge({ severity }: { severity: string }) {
  const Icon = SEV_ICON[severity] || Info
  return <span className={`sev sev-${severity}`}><Icon size={12} aria-hidden="true" />{severity}</span>
}

const TYPE_LABEL: Record<string, string> = {
  call_burst: 'Call burst', high_frequency_communication: 'High-frequency communication', bulk_sms: 'Bulk SMS pattern',
  abrupt_frequency_change: 'Abrupt frequency change', calling_hour_change: 'Calling-hour change',
  imei_multiple_numbers: 'IMEI with multiple numbers', number_multiple_imeis: 'Number with multiple IMEIs',
  data_quality: 'Missing / inconsistent fields',
}

const THRESHOLDS: Array<[string, string]> = [
  ['burst_min_records', 'Call burst – records'], ['burst_window_minutes', 'Call burst – within (minutes)'],
  ['high_freq_pair_daily', 'Same pair – records per day'], ['bulk_sms_min_messages', 'Bulk SMS – messages'],
  ['bulk_sms_min_recipients', 'Bulk SMS – recipients'], ['change_ratio', 'Sudden change – times the usual'],
]

/** "rule:field_validation:invalid_imei_format" -> "Rule: field validation – invalid imei format" (the code stays readable, not hidden). */
export function methodText(method: string | null | undefined): string {
  const s = String(method || '')
  if (!s) return '–'
  const [head, ...rest] = s.split(':')
  const words = (v: string) => v.replace(/_/g, ' ')
  return head === 'rule' ? `Rule: ${rest.map(words).join(' – ')}` : words(s)
}

/** { min_records: 5, check: 'invalid_imei_format' } -> "min records: 5, check: invalid imei format". */
export function thresholdText(thresholds: Record<string, unknown> | null | undefined): string {
  const entries = Object.entries(thresholds || {})
  if (!entries.length) return '–'
  return entries.map(([k, v]) => `${k.replace(/_/g, ' ')}: ${String(v).replace(/_/g, ' ')}`).join(', ')
}

const isoDay = (d: Date): string => `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`
/** The last 12 months, shown in the date boxes until the analyst changes them. */
export function lastYear(now: Date = new Date()): { start_date: string; end_date: string } {
  const from = new Date(now.getTime())
  from.setFullYear(from.getFullYear() - 1)
  return { start_date: isoDay(from), end_date: isoDay(now) }
}

/** The form: number, dates and the optional detection thresholds (all text until sent). */
type AnomalyForm = Record<string, string>

export default function Anomalies() {
  const { caseId } = useCase()
  const [form, setForm] = useState<AnomalyForm>(() => ({ number: '', ...lastYear() }))
  const [applied, setApplied] = useState<AnomalyForm>(form)
  const [typeFilter, setTypeFilter] = useState('')
  const [severityFilter, setSeverityFilter] = useState('')
  const active = useActiveNumbers(caseId)
  const q = useApi<AnomaliesResponse>(() => api.anomalies({ case_id: caseId, ...applied }), [caseId, JSON.stringify(applied)], { enabled: Boolean(caseId) })
  const set = (k: string) => (e: ChangeEvent<HTMLInputElement | HTMLSelectElement>) => setForm({ ...form, [k]: e.target.value })

  if (!caseId) return <><PageHeader title="Communication Anomalies" /><NeedCase /></>
  return (
    <div className="stack">
      <PageHeader title="Communication Anomalies" description="Explainable, rule-based indicators for analyst review." />
      <Card>
        <form onSubmit={(e) => { e.preventDefault(); setApplied(form) }}>
          <div className="filters">
            <Field label="Number" hint="Empty = whole case"><NumberInput value={form.number} onChange={set('number')} suggestions={active} /></Field>
            <DateRange value={form} onChange={setForm} />
            <div className="row"><button className="btn btn-primary" type="submit"><RefreshCw size={14} aria-hidden="true" /> Evaluate</button></div>
          </div>
          <details className="more-filters" data-section="thresholds">
            <summary>Detection thresholds (the defaults are used when empty)</summary>
            <div className="filters">
              {THRESHOLDS.map(([k, label]) => (
                <Field key={k} label={label} hint={q.data ? `default ${q.data.thresholds[k]}` : ''}>
                  <input type="number" min="1" step="any" value={form[k] || ''} onChange={set(k)} />
                </Field>
              ))}
            </div>
          </details>
        </form>
      </Card>
      <DataState {...q} onRetry={q.reload}>
        {(d) => {
          const count = (v: string) => d.findings.filter((f) => f.severity === v).length
          const ran = d.rules_evaluated.filter((r) => r.status !== 'insufficient_data').length
          const ordered = [...d.findings].sort((a, b) => (SEV_ORDER[a.severity] ?? 3) - (SEV_ORDER[b.severity] ?? 3))
          const findings = ordered.filter((f) => (!typeFilter || f.anomaly_type === typeFilter) && (!severityFilter || f.severity === severityFilter))
          return (
            <>
              <p className="summary-line" data-section="anomaly-summary">
                <strong>{d.findings.length}</strong> indicator{d.findings.length === 1 ? '' : 's'}
                {` · ${count('high')} high · ${count('medium')} medium · ${count('low')} low`}
                {` · ${d.records_evaluated} records checked · ${ran} of ${d.rules_evaluated.length} rules ran`}
                {d.insufficient_data.length > 0 ? ` (${d.insufficient_data.length} need more data)` : ''}
              </p>
              {d.findings.length > 3 && (
                <div className="filters anomaly-filters">
                  <Field label="Severity">
                    <select value={severityFilter} onChange={(e) => setSeverityFilter(e.target.value)}>
                      <option value="">All</option><option value="high">High</option><option value="medium">Medium</option><option value="low">Low</option>
                    </select>
                  </Field>
                  <Field label="Indicator type">
                    <select value={typeFilter} onChange={(e) => setTypeFilter(e.target.value)}>
                      <option value="">All ({d.findings.length})</option>
                      {Object.entries(TYPE_LABEL).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
                    </select>
                  </Field>
                </div>
              )}
              {!findings.length ? (
                <div className="state state-empty empty-professional" data-section="no-indicator">
                  <ShieldCheck size={22} aria-hidden="true" />
                  <div>
                    <strong>{d.findings.length ? 'No indicator matches these filters' : 'No indicator was raised'}</strong>
                    <div className="muted">
                      {d.findings.length
                        ? 'Clear a filter to see the other indicators of this evaluation.'
                        : `${d.records_evaluated} record(s) were checked against ${d.rules_evaluated.length} rule(s) and none met its threshold. This is not a statement that nothing happened: only these rules ran.`}
                    </div>
                  </div>
                </div>
              ) : findings.map((f) => (
                <article key={f.finding_id} className="finding">
                  <div className="finding-head">
                    <SeverityBadge severity={f.severity} />
                    <strong>{f.title}</strong>
                    <span className="chip">{TYPE_LABEL[f.anomaly_type] || f.anomaly_type}</span>
                  </div>
                  <p>{f.description}</p>
                  <dl>
                    {f.entity.type !== 'dataset' && <><dt>Subject</dt><dd>{f.entity.type}: <span className="mono">{f.entity.value}</span></dd></>}
                    <dt>Observed</dt><dd>{fmtDateTime(f.observation_start)} – {fmtDateTime(f.observation_end)}</dd>
                    <dt>Supporting records</dt><dd><EvidenceButton recordIds={f.supporting_record_ids} count={f.supporting_record_count} title={f.title} /></dd>
                  </dl>
                  <details className="why">
                    <summary>Why was this raised?</summary>
                    <dl>
                      <dt>Detection reason</dt><dd>{f.detection_reason}</dd>
                      <dt>Method</dt><dd className="small">{methodText(f.detection_method)}</dd>
                      <dt>Thresholds</dt><dd className="small">{thresholdText(f.thresholds)}</dd>
                      <dt>Evidence quality</dt><dd>{f.confidence} – {f.evidence_quality}</dd>
                    </dl>
                  </details>
                </article>
              ))}
              <Disclaimer>{d.disclaimer}</Disclaimer>
              <details className="limits" data-section="how-checked">
                <summary>How this was checked ({ran} of {d.rules_evaluated.length} rules ran on {d.records_evaluated} record(s))</summary>
                <div className="table-wrap">
                  <table className="table">
                    <thead><tr><th scope="col">Rule</th><th scope="col">Status</th><th scope="col" className="num">Indicators</th></tr></thead>
                    <tbody>{d.rules_evaluated.map((r) => (
                      <tr key={r.rule}><td>{TYPE_LABEL[r.rule] || r.rule}</td>
                        <td>{r.status === 'insufficient_data' ? 'Insufficient data' : 'Evaluated'}</td><td className="num">{r.findings}</td></tr>
                    ))}</tbody>
                  </table>
                </div>
                {d.insufficient_data.length > 0 && (
                  <>
                    <h4>Needs more data</h4>
                    <ul className="notes">{d.insufficient_data.map((x) => <li key={x.rule}><strong>{TYPE_LABEL[x.rule] || x.rule}:</strong> {x.reason}</li>)}</ul>
                  </>
                )}
              </details>
            </>
          )
        }}
      </DataState>
    </div>
  )
}
