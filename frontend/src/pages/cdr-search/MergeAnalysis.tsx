import { useMemo, useState, type ChangeEvent, type ReactNode } from 'react'
import { useSearchParams } from 'react-router'
import { Plus, RefreshCw } from 'lucide-react'
import { api } from '../../api/cdr-search/client'
import { ChartCard } from '../../components/cdr-search/Charts'
import { Card, DateRange, Disclaimer, EvidenceButton, Field, PageHeader } from '../../components/cdr-search/Common'
import { DataState, NeedCase, Notes } from '../../components/cdr-search/DataState'
import { SuggestedNumbers, useActiveNumbers } from '../../components/cdr-search/NumberPicker'
import { useCase } from '../../state/cdr-search/CaseContext'
import { useApi } from '../../hooks/cdr-search/useApi'
import { fmtDateTime, fmtDuration } from '../../lib/cdr-search/format'
import type { MergeResponse } from '../../types/cdr-search/types'

/** Split what the analyst typed (commas, spaces or new lines) into unique values. */
export function parseList(text: string | null | undefined): string[] {
  return [...new Set(String(text || '').split(/[\s,;]+/).map((v) => v.trim()).filter(Boolean))]
}

type KindId = 'numbers' | 'imeis' | 'imsis'

const KINDS: Array<{ id: KindId; label: string; param: string; type: string; hint: string }> = [
  { id: 'numbers', label: 'Phone numbers', param: 'numbers', type: 'number', hint: 'e.g. 9810000001, +91 98100 00002' },
  { id: 'imeis', label: 'IMEIs', param: 'imeis', type: 'imei', hint: 'handsets' },
  { id: 'imsis', label: 'IMSIs', param: 'imsis', type: 'imsi', hint: 'SIM cards' },
]
const short = (v: string | null | undefined): string => v ?? '–'

interface MergeForm {
  numbers: string
  imeis: string
  imsis: string
  start_date: string
  end_date: string
}

export default function MergeAnalysis() {
  const { caseId } = useCase()
  const active = useActiveNumbers(caseId)
  const [search, setSearch] = useSearchParams()
  const initial: MergeForm = { numbers: search.get('numbers') || '', imeis: search.get('imeis') || '', imsis: search.get('imsis') || '',
    start_date: search.get('start_date') || '', end_date: search.get('end_date') || '' }
  const [form, setForm] = useState<MergeForm>(initial)
  const [applied, setApplied] = useState<MergeForm>(initial)
  const hasIds = KINDS.some((k) => parseList(applied[k.id]).length > 0)
  const params = useMemo(() => ({ case_id: caseId, numbers: parseList(applied.numbers), imeis: parseList(applied.imeis),
    imsis: parseList(applied.imsis), start_date: applied.start_date, end_date: applied.end_date }), [caseId, applied])
  const q = useApi<MergeResponse>(() => api.merge(params), [caseId, JSON.stringify(params)], { enabled: Boolean(caseId) && hasIds })
  const set = (k: keyof MergeForm) => (e: ChangeEvent<HTMLTextAreaElement | HTMLInputElement | HTMLSelectElement>) => setForm({ ...form, [k]: e.target.value })

  const run = (next: MergeForm) => {
    setApplied(next)
    const sp: Record<string, string> = {}
    Object.entries(next).forEach(([k, v]) => { if (v) sp[k] = v })
    setSearch(sp, { replace: true })  // the group is in the address, so it can be bookmarked or shared
  }
  const addToGroup = (kind: string, value: string) => {
    const key = (KINDS.find((k) => k.type === kind) as (typeof KINDS)[number]).id
    const list = parseList(form[key])
    if (list.includes(value)) return
    const next = { ...form, [key]: [...list, value].join(', ') }
    setForm(next)
    run(next)
  }

  if (!caseId) return <><PageHeader title="Merge Analysis" /><NeedCase /></>
  return (
    <div className="stack">
      <PageHeader title="Merge Analysis"
        description="Analyse the numbers, IMEIs and IMSIs of one possible subject as a single group." />
      <Card>
        <form className="filters" onSubmit={(e) => { e.preventDefault(); run(form) }}>
          {KINDS.map((k) => (
            <Field key={k.id} label={k.label} hint={`One per line or separated by commas (${k.hint})`}>
              <textarea rows={3} value={form[k.id]} onChange={set(k.id)} aria-label={k.label} />
            </Field>
          ))}
          <div className="filters-wide">
            <SuggestedNumbers suggestions={active} taken={parseList(form.numbers)}
                              onPick={(n) => setForm({ ...form, numbers: [...parseList(form.numbers), n].join(', ') })} />
          </div>
          <DateRange value={form} onChange={setForm} />
          <div className="row"><button className="btn btn-primary" type="submit"><RefreshCw size={14} aria-hidden="true" /> Merge and analyse</button></div>
        </form>
      </Card>
      {!hasIds && <p className="muted">Enter at least one number, IMEI or IMSI. Copy the page address to share this analysis.</p>}
      {hasIds && (
        <DataState {...q} onRetry={q.reload}>
          {(d) => <MergeResult d={d} onAdd={addToGroup} />}
        </DataState>
      )}
    </div>
  )
}

function Table({ head, children, empty }: { head: string[]; children?: ReactNode; empty?: boolean }) {
  return (
    <div className="table-wrap">
      <table className="table">
        <thead><tr>{head.map((h) => <th key={h} scope="col">{h}</th>)}</tr></thead>
        <tbody>{children}</tbody>
      </table>
      {empty && <p className="muted">None.</p>}
    </div>
  )
}

export function MergeResult({ d, onAdd }: { d: MergeResponse; onAdd: (kind: string, value: string) => void }) {
  const t = d.totals
  return (
    <>
      <Disclaimer>{d.notes[d.notes.length - 1]}</Disclaimer>
      <Notes notes={d.notes.slice(0, -1)} />
      <Card title="Combined activity">
        <dl className="kv" data-section="merge-totals">
          <div><dt>Records</dt><dd>{t.records}</dd></div>
          <div><dt>Calls / SMS / data</dt><dd>{t.calls} / {t.sms} / {t.data}</dd></div>
          <div><dt>Total call duration</dt><dd>{fmtDuration(t.total_duration_seconds)}</dd></div>
          <div><dt>Numbers / IMEIs / IMSIs seen</dt><dd>{t.numbers} / {t.imeis} / {t.imsis}</dd></div>
          <div><dt>Active days</dt><dd>{t.active_days}</dd></div>
          <div><dt>First / last record</dt><dd>{t.first_record_at ? `${fmtDateTime(t.first_record_at)} – ${fmtDateTime(t.last_record_at)}` : '–'}</dd></div>
        </dl>
      </Card>
      {d.daily.length > 0 && (
        <ChartCard title="Activity of the whole group per day" data={d.daily.map((x) => ({ ...x, label: x.date }))} xKey="label" xLabel="Day"
                   series={[{ key: 'total', label: 'Records' }]} />
      )}
      <Card title={`Identifiers (${d.identifiers.length})`}>
        <Table head={['Type', 'Value', 'In group', 'Records', 'First observed', 'Last observed', 'Evidence']} empty={!d.identifiers.length}>
          {d.identifiers.map((i) => (
            <tr key={`${i.type}:${i.value}`}>
              <td>{i.type.toUpperCase()}</td><td className="mono">{i.value}</td>
              <td>{i.in_group ? 'Yes' : <span className="muted">Recorded with the group</span>}</td>
              <td className="num">{i.record_count}</td>
              <td>{i.first_observed ? fmtDateTime(i.first_observed) : '–'}</td><td>{i.last_observed ? fmtDateTime(i.last_observed) : '–'}</td>
              <td>{i.record_count > 0 && <EvidenceButton recordIds={i.supporting_record_ids} count={i.record_count} title={`${i.type.toUpperCase()} ${i.value}`} />}</td>
            </tr>
          ))}
        </Table>
      </Card>
      <Card title={`Which number was used with which handset and SIM (${d.cross_use.length})`}>
        <Table head={['Number', 'IMEI', 'IMSI', 'Records', 'First observed', 'Last observed', 'Evidence']} empty={!d.cross_use.length}>
          {d.cross_use.map((c) => (
            <tr key={`${c.number}|${c.imei}|${c.imsi}`}>
              <td className="mono">{short(c.number)}</td><td className="mono">{short(c.imei)}</td><td className="mono">{short(c.imsi)}</td>
              <td className="num">{c.record_count}</td><td>{fmtDateTime(c.first_observed)}</td><td>{fmtDateTime(c.last_observed)}</td>
              <td><EvidenceButton recordIds={c.supporting_record_ids} count={c.record_count} title={`${short(c.number)} / ${short(c.imei)}`} /></td>
            </tr>
          ))}
        </Table>
      </Card>
      <Card title={`Switches between numbers, handsets and SIMs (${d.switches.length}${d.switches_truncated ? '+' : ''})`}>
        <p className="muted small">Each row is the first record after the subject started using a different number, IMEI or IMSI than in the record before. A switch can also mean two people share the group.</p>
        <Table head={['At', 'Changed', 'From (number / IMEI / IMSI)', 'To (number / IMEI / IMSI)', 'Evidence']} empty={!d.switches.length}>
          {d.switches.map((s, i) => (
            <tr key={`${s.at}|${i}`}>
              <td>{fmtDateTime(s.at)}</td><td>{s.changed.join(', ')}</td>
              <td className="mono small">{short(s.from.number)} / {short(s.from.imei)} / {short(s.from.imsi)}</td>
              <td className="mono small">{short(s.to.number)} / {short(s.to.imei)} / {short(s.to.imsi)}</td>
              <td><EvidenceButton recordIds={s.record_ids} count={s.record_ids.length} title="Switch" /></td>
            </tr>
          ))}
        </Table>
      </Card>
      <Card title={`Suggested additions (${d.suggested_additions.length})`}>
        <p className="muted small">Identifiers that are not in your group but were recorded together with it. A shared IMEI or IMSI is an observation, not proof that the same person used them: add only what you judge to belong to the subject.</p>
        <Table head={['Type', 'Value', 'Recorded together with', 'Records', 'Evidence', '']} empty={!d.suggested_additions.length}>
          {d.suggested_additions.map((s) => (
            <tr key={`${s.type}:${s.value}`}>
              <td>{s.type.toUpperCase()}</td><td className="mono">{s.value}</td>
              <td className="mono small">{s.recorded_together_with.join(', ') || '–'}</td><td className="num">{s.record_count}</td>
              <td><EvidenceButton recordIds={s.supporting_record_ids} count={s.record_count} title={`${s.type.toUpperCase()} ${s.value}`} /></td>
              <td><button className="btn btn-sm" onClick={() => onAdd(s.type, s.value)}><Plus size={13} aria-hidden="true" /> Add to group</button></td>
            </tr>
          ))}
        </Table>
      </Card>
      <Card title={`Contacts of the group (${d.contacts.length})`}>
        <p className="muted small">Numbers the group's numbers contacted. Contacts shared by several of the group's numbers come first.</p>
        <Table head={['Contact', 'Records', 'Shared by', 'Per number', 'First observed', 'Last observed', 'Evidence']} empty={!d.contacts.length}>
          {d.contacts.map((c) => (
            <tr key={c.contact_number}>
              <td className="mono">{c.contact_number}</td><td className="num">{c.total_count}</td><td className="num">{c.shared_by_numbers}</td>
              <td className="small">{Object.entries(c.per_number).map(([n, k]) => `${n}: ${k}`).join(', ')}</td>
              <td>{fmtDateTime(c.first_observed)}</td><td>{fmtDateTime(c.last_observed)}</td>
              <td><EvidenceButton recordIds={c.supporting_record_ids} count={c.total_count} title={`Contact ${c.contact_number}`} /></td>
            </tr>
          ))}
        </Table>
      </Card>
      <Card title={`Communication between the group's own numbers (${d.internal_contacts.length})`}>
        <Table head={['Numbers', 'Records', 'First observed', 'Last observed', 'Evidence']} empty={!d.internal_contacts.length}>
          {d.internal_contacts.map((c) => (
            <tr key={c.numbers.join('|')}>
              <td className="mono">{c.numbers.join(' ↔ ')}</td><td className="num">{c.record_count}</td>
              <td>{fmtDateTime(c.first_observed)}</td><td>{fmtDateTime(c.last_observed)}</td>
              <td><EvidenceButton recordIds={c.supporting_record_ids} count={c.record_count} title={c.numbers.join(' ↔ ')} /></td>
            </tr>
          ))}
        </Table>
      </Card>
      <Card title={`Towers used by the group (${d.towers.length})`}>
        <Table head={['Tower', 'LAC', 'Records', 'Numbers', 'First observed', 'Last observed', 'Evidence']} empty={!d.towers.length}>
          {d.towers.map((w) => (
            <tr key={`${w.tower_id}|${w.lac}`}>
              <td className="mono">{w.tower_id}</td><td>{short(w.lac)}</td><td className="num">{w.record_count}</td>
              <td className="mono small">{w.numbers.join(', ')}</td><td>{fmtDateTime(w.first_observed)}</td><td>{fmtDateTime(w.last_observed)}</td>
              <td><EvidenceButton recordIds={w.supporting_record_ids} count={w.record_count} title={`Tower ${w.tower_id}`} /></td>
            </tr>
          ))}
        </Table>
      </Card>
    </>
  )
}
