import { useState, type ChangeEvent } from 'react'
import { RefreshCw } from 'lucide-react'
import { api } from '../../api/cdr-search/client'
import { ChartCard } from '../../components/cdr-search/Charts'
import { Card, DateRange, EvidenceButton, Field, PageHeader, ShareBar } from '../../components/cdr-search/Common'
import { DataState, NeedCase } from '../../components/cdr-search/DataState'
import { NumberInput, useActiveNumbers } from '../../components/cdr-search/NumberPicker'
import { useCase } from '../../state/cdr-search/CaseContext'
import { useApi } from '../../hooks/cdr-search/useApi'
import { fmtDateTime, fmtDuration } from '../../lib/cdr-search/format'
import type { TopContactsResponse } from '../../types/cdr-search/types'

interface TopContactsForm {
  number: string
  limit: string
  start_date: string
  end_date: string
}

/** `embedded`: shown as a section of the Contacts page (that page supplies the heading). */
export default function TopContacts({ embedded = false }: { embedded?: boolean }) {
  const { caseId } = useCase()
  const active = useActiveNumbers(caseId)
  const [form, setForm] = useState<TopContactsForm>({ number: '', limit: '10', start_date: '', end_date: '' })
  const [applied, setApplied] = useState<TopContactsForm>(form)
  const q = useApi<TopContactsResponse>(() => api.topContacts({ case_id: caseId, ...applied }), [caseId, JSON.stringify(applied)], { enabled: Boolean(caseId) })
  const set = (k: keyof TopContactsForm) => (e: ChangeEvent<HTMLInputElement | HTMLSelectElement>) => setForm({ ...form, [k]: e.target.value })

  if (!caseId) return embedded ? <NeedCase /> : <><PageHeader title="Top Contacts" /><NeedCase /></>
  return (
    <div className="stack">
      {!embedded && <PageHeader title="Top Contacts" description="Most frequent contacts of a number, or the most active numbers in the case." />}
      <Card>
        <form className="filters" onSubmit={(e) => { e.preventDefault(); setApplied(form) }}>
          <Field label="Subscriber number" hint="Empty = most active numbers in case"><NumberInput value={form.number} onChange={set('number')} suggestions={active} /></Field>
          <Field label="Show top">
            <select value={form.limit} onChange={set('limit')}>{[10, 25, 50, 100].map((n) => <option key={n}>{n}</option>)}</select>
          </Field>
          <DateRange value={form} onChange={setForm} />
          <div className="row"><button className="btn btn-primary" type="submit"><RefreshCw size={14} aria-hidden="true" /> Analyse</button></div>
        </form>
      </Card>
      <DataState {...q} onRetry={q.reload} isEmpty={(d) => !d.contacts.length} emptyTitle="No contacts found">
        {(d) => {
          const listed = d.contacts.reduce((a, c) => a + c.total_count, 0)
          return (
          <>
            <ChartCard title={d.mode === 'contacts_of_number' ? `Contacts of ${d.searched_number}` : 'Most active numbers'}
                       data={d.contacts.map((c) => ({
                         label: c.contact_number, outgoing_count: c.outgoing_count, incoming_count: c.incoming_count,
                         unknown_direction_count: c.unknown_direction_count,
                       }))} xKey="label" xLabel="Number" stacked
                       series={[{ key: 'outgoing_count', label: 'Outgoing' }, { key: 'incoming_count', label: 'Incoming' },
                                { key: 'unknown_direction_count', label: 'Unknown direction' }]}
                       note={d.mode === 'contacts_of_number' ? 'Directions are relative to the searched number.' : 'Directions are relative to each listed number.'} />
            <Card title="Contact table">
              <div className="table-wrap">
                <table className="table">
                  <thead><tr>
                    <th scope="col">#</th><th scope="col">Number</th><th scope="col" className="num">Outgoing</th>
                    <th scope="col" className="num">Incoming</th><th scope="col" className="num">Unknown dir.</th>
                    <th scope="col" className="num">Total</th><th scope="col" className="num">Calls</th><th scope="col" className="num">SMS</th>
                    <th scope="col" className="num">Duration</th><th scope="col" title="Share of the records of the listed contacts">Share</th><th scope="col">First</th><th scope="col">Last observed</th><th scope="col">Evidence</th>
                  </tr></thead>
                  <tbody>{d.contacts.map((c, i) => (
                    <tr key={c.contact_number}>
                      <td>{i + 1}</td><td className="mono" title={`Recorded as: ${c.raw_values.join(', ')}`}>{c.contact_number}</td>
                      <td className="num">{c.outgoing_count}</td><td className="num">{c.incoming_count}</td>
                      <td className="num">{c.unknown_direction_count}</td><td className="num"><strong>{c.total_count}</strong></td>
                      <td className="num">{c.call_count}</td><td className="num">{c.sms_count}</td>
                      <td className="num">{fmtDuration(c.total_duration_seconds)}</td>
                      <td><ShareBar value={c.total_count} total={listed} /></td>
                      <td>{fmtDateTime(c.first_observed)}</td><td>{fmtDateTime(c.last_observed)}</td>
                      <td><EvidenceButton recordIds={c.supporting_record_ids} count={c.total_count}
                                          title={d.searched_number ? `${d.searched_number} ↔ ${c.contact_number}` : `Records of ${c.contact_number}`} /></td>
                    </tr>
                  ))}</tbody>
                </table>
              </div>
            </Card>
            <p className="muted small">Share = the contact's records as a percentage of the records of all listed contacts.</p>
          </>
          )
        }}
      </DataState>
    </div>
  )
}
