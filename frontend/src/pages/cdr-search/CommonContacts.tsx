import { useState, type FormEvent } from 'react'
import { Plus, Search as SearchIcon, X } from 'lucide-react'
import { api } from '../../api/cdr-search/client'
import { Card, DateRange, Disclaimer, EvidenceButton, Field, PageHeader, ShareBar } from '../../components/cdr-search/Common'
import { DataState, NeedCase, Notes } from '../../components/cdr-search/DataState'
import { NumberInput, useActiveNumbers } from '../../components/cdr-search/NumberPicker'
import { useCase } from '../../state/cdr-search/CaseContext'
import { useApi } from '../../hooks/cdr-search/useApi'
import { fmtDateTime, fmtDuration } from '../../lib/cdr-search/format'
import type { CommonContactsResponse, SubscriberContactStats } from '../../types/cdr-search/types'

interface CommonContactsRequest {
  numbers: string[]
  min_shared: string
  start_date: string
  end_date: string
}

/** `embedded`: shown as a section of the Contacts page (that page supplies the heading). */
export default function CommonContacts({ embedded = false }: { embedded?: boolean }) {
  const { caseId } = useCase()
  const active = useActiveNumbers(caseId)
  const [numbers, setNumbers] = useState<string[]>(['', ''])
  const [range, setRange] = useState({ start_date: '', end_date: '' })
  const [minShared, setMinShared] = useState('')
  const [applied, setApplied] = useState<CommonContactsRequest | null>(null)
  const q = useApi<CommonContactsResponse>(() => api.commonContacts({ case_id: caseId, ...applied }), [caseId, JSON.stringify(applied)],
    { enabled: Boolean(caseId && applied) })

  if (!caseId) return embedded ? <NeedCase /> : <><PageHeader title="Common Contacts" /><NeedCase /></>
  const valid = numbers.map((n) => n.trim()).filter(Boolean)
  const submit = (e: FormEvent) => { e.preventDefault(); setApplied({ numbers: valid, min_shared: minShared, ...range }) }
  return (
    <div className="stack">
      {!embedded && <PageHeader title="Common Contacts" description="Compare two to ten subscriber numbers and find the contacts they share." />}
      <Card>
        <form onSubmit={submit} className="stack">
          <div className="filters">
            {numbers.map((n, i) => (
              <Field key={i} label={`Subscriber ${i + 1}`}>
                <div className="row" style={{ flexWrap: 'nowrap' }}>
                  <NumberInput value={n} suggestions={active} onChange={(e) => setNumbers(numbers.map((x, j) => (j === i ? e.target.value : x)))} />
                  {numbers.length > 2 && (
                    <button type="button" className="btn btn-icon" aria-label={`Remove subscriber ${i + 1}`}
                            onClick={() => setNumbers(numbers.filter((_, j) => j !== i))}><X size={14} /></button>
                  )}
                </div>
              </Field>
            ))}
            {numbers.length < 10 && (
              <div><button type="button" className="btn" onClick={() => setNumbers([...numbers, ''])}><Plus size={14} aria-hidden="true" /> Add number</button></div>
            )}
          </div>
          <div className="filters">
            <DateRange value={range} onChange={setRange} />
            <Field label="Shared by at least" hint="Default: all subscribers">
              <select value={minShared} onChange={(e) => setMinShared(e.target.value)}>
                <option value="">All selected</option>
                {Array.from({ length: Math.max(valid.length - 2, 0) }, (_, i) => i + 2).map((n) => <option key={n} value={n}>{n}</option>)}
              </select>
            </Field>
            <div className="row"><button className="btn btn-primary" type="submit" disabled={valid.length < 2}>
              <SearchIcon size={14} aria-hidden="true" /> Compare</button></div>
          </div>
        </form>
      </Card>
      {!applied ? <p className="muted">Enter at least two numbers to compare.</p> : (
        <DataState {...q} onRetry={q.reload}>
          {(d) => (
            <>
              <Card title="Selected subscribers">
                <div className="chips">{d.numbers.map((n) => <span key={n} className="chip mono">{n}: {d.subscriber_totals[n]} records</span>)}</div>
                {d.direct_links_between_selected.length > 0 && (
                  <>
                    <h4>Direct communication between selected numbers</h4>
                    <ul className="notes">{d.direct_links_between_selected.map((l) => (
                      <li key={l.numbers.join('-')}>{l.numbers.join(' ↔ ')}: {l.count} record(s), {fmtDateTime(l.first_observed)} – {fmtDateTime(l.last_observed)}{' '}
                        <EvidenceButton recordIds={l.record_ids} count={l.count} title={l.numbers.join(' ↔ ')} label="records" /></li>
                    ))}</ul>
                  </>
                )}
              </Card>
              <Card title={`Common contacts (${d.common_contacts.length})`}>
                {!d.common_contacts.length ? <p className="muted">No contact is shared by at least {d.min_shared} of the selected numbers.</p> : (
                  <div className="table-wrap">
                    <table className="table">
                      <thead><tr><th scope="col">Contact</th><th scope="col" className="num">Shared by</th>
                        {d.numbers.map((n) => <th key={n} scope="col" className="num mono">{n}</th>)}<th scope="col" className="num">Total</th><th scope="col" className="num">Duration</th><th scope="col" title="Share of the records of all common contacts">Share</th></tr></thead>
                      <tbody>{d.common_contacts.map((c) => (
                        <tr key={c.contact_number}>
                          <td className="mono">{c.contact_number}</td><td className="num">{c.shared_by}/{d.numbers.length}</td>
                          {d.numbers.map((n) => {
                            const s = c.per_subscriber[n]
                            return (
                              <td key={n} className="num">
                                {s ? (
                                  <>
                                    <div><strong>{s.count}</strong> <span className="muted small">(out {s.outgoing} / in {s.incoming}{s.unknown_direction ? ` / ? ${s.unknown_direction}` : ''})</span></div>
                                    <EvidenceButton recordIds={s.record_ids} count={s.count} title={`${n} ↔ ${c.contact_number}`} label="records" />
                                  </>
                                ) : <span className="muted">—</span>}
                              </td>
                            )
                          })}
                          <td className="num">{c.total_count}</td>
                          <td className="num">{(() => {
                            const parts = Object.values(c.per_subscriber).filter((s): s is SubscriberContactStats => Boolean(s))
                            return parts.length && parts.every((s) => s.total_duration_seconds != null)
                              ? fmtDuration(parts.reduce((a, s) => a + (s.total_duration_seconds ?? 0), 0)) : '—'
                          })()}</td>
                          <td><ShareBar value={c.total_count} total={d.common_contacts.reduce((a, x) => a + x.total_count, 0)} /></td>
                        </tr>
                      ))}</tbody>
                    </table>
                  </div>
                )}
              </Card>
              <Notes notes={d.notes} />
              <Disclaimer>Out/in counts are relative to each selected subscriber; “?” marks records without a recorded direction.</Disclaimer>
            </>
          )}
        </DataState>
      )}
    </div>
  )
}
