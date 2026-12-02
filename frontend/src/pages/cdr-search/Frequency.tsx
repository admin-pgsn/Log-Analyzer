import { useState, type ChangeEvent } from 'react'
import { RefreshCw } from 'lucide-react'
import { api } from '../../api/cdr-search/client'
import { ChartCard } from '../../components/cdr-search/Charts'
import { Card, DateRange, Field, PageHeader, StatCard } from '../../components/cdr-search/Common'
import { NumberInput, SuggestedNumbers, useActiveNumbers } from '../../components/cdr-search/NumberPicker'
import BehaviourPanel from '../../components/cdr-search/BehaviourPanel'
import { DataState, NeedCase, Notes } from '../../components/cdr-search/DataState'
import { useCase } from '../../state/cdr-search/CaseContext'
import { useApi } from '../../hooks/cdr-search/useApi'
import { fmtDuration, tzLabel } from '../../lib/cdr-search/format'
import type { FrequencyResponse, FrequencyTotals, SearchResponse } from '../../types/cdr-search/types'

// Duration distribution buckets (seconds); computed from the matching records returned by the search API.
const BUCKETS: Array<[string, number, number]> = [['0-30 s', 0, 30], ['30-60 s', 30, 60], ['1-2 min', 60, 120], ['2-5 min', 120, 300],
  ['5-10 min', 300, 600], ['10+ min', 600, Infinity]]
export function durationBuckets(items: Array<{ duration_seconds?: number | null }>): Array<{ label: string; records: number }> {
  const counts = BUCKETS.map(([label]) => ({ label, records: 0 }))
  items.forEach((r) => {
    const seconds = r.duration_seconds
    if (seconds === null || seconds === undefined) return
    const i = BUCKETS.findIndex(([, lo, hi]) => seconds >= lo && seconds < hi)
    if (i >= 0) counts[i].records += 1
  })
  return counts
}

const DIR_SERIES = [{ key: 'outgoing', label: 'Outgoing' }, { key: 'incoming', label: 'Incoming' },
  { key: 'unknown_direction', label: 'Unknown direction' }]

export interface VolumeTile {
  label: string
  value: number
  hint?: string
}

/** Volume tiles that add up: calls + SMS + data + unclassified = total (uses the API's own counts when it sends them). */
export function volumeTiles(t: FrequencyTotals): VolumeTile[] {
  const n = (v: number | null | undefined): number => v ?? 0
  const calls = t.call_records ?? n(t.outgoing_calls) + n(t.incoming_calls) + n(t.calls_unknown_direction)
  const sms = n(t.outgoing_sms) + n(t.incoming_sms) + n(t.sms_unknown_direction)
  const data = n(t.data_records)
  const other = t.unclassified_records ?? Math.max(0, n(t.total_records) - calls - sms - data)
  const split = (o: number, i: number, u: number) => `${o} outgoing · ${i} incoming${u ? ` · ${u} direction unknown` : ''}`
  return [
    { label: 'Total records', value: n(t.total_records) },
    { label: 'Calls', value: calls, hint: split(n(t.outgoing_calls), n(t.incoming_calls), n(t.calls_unknown_direction)) },
    { label: 'SMS', value: sms, hint: split(n(t.outgoing_sms), n(t.incoming_sms), n(t.sms_unknown_direction)) },
    { label: 'Data records', value: data },
    ...(other > 0 ? [{ label: 'Unclassified', value: other, hint: 'no call, SMS or data type recorded' }] : []),
  ]
}

const GRAINS: Array<[string, string]> = [['day', 'Day'], ['week', 'Week'], ['month', 'Month']]

interface FrequencyForm {
  number: string
  comm_category: string
  start_date: string
  end_date: string
  day_start_hour: string
  night_start_hour: string
  period: string
}

export default function Frequency() {
  const { caseId } = useCase()
  const active = useActiveNumbers(caseId)
  const [grain, setGrain] = useState<string | null>(null)  // null = chosen from the length of the period
  const [form, setForm] = useState<FrequencyForm>({ number: '', comm_category: '', start_date: '', end_date: '', day_start_hour: '6', night_start_hour: '22', period: 'week' })
  const [applied, setApplied] = useState<FrequencyForm>(form)
  const { day_start_hour: dayStart, night_start_hour: nightStart, period, ...filters } = applied // behaviour settings are not frequency filters
  const q = useApi<FrequencyResponse>(() => api.frequency({ case_id: caseId, ...filters }), [caseId, JSON.stringify(filters)], { enabled: Boolean(caseId) })
  const dist = useApi<SearchResponse>(() => api.search({ case_id: caseId, number: applied.number, comm_category: applied.comm_category,
    start_date: applied.start_date, end_date: applied.end_date, page_size: 500, sort_by: 'duration_seconds', sort_order: 'desc' }),
  [caseId, JSON.stringify(filters)], { enabled: Boolean(caseId) })
  const set = (k: keyof FrequencyForm) => (e: ChangeEvent<HTMLInputElement | HTMLSelectElement>) => setForm({ ...form, [k]: e.target.value })

  if (!caseId) return <><PageHeader title="Frequency & Behaviour" /><NeedCase /></>
  return (
    <div className="stack">
      <PageHeader title="Frequency & Behaviour" description="Counts, durations and activity patterns; add a number for its behaviour profile." />
      <Card>
        <form onSubmit={(e) => { e.preventDefault(); setApplied(form) }}>
          <div className="filters">
            <Field label="Number">
              <NumberInput value={form.number} onChange={set('number')} suggestions={active} placeholder="Empty = whole case" />
            </Field>
            <Field label="Category">
              <select value={form.comm_category} onChange={set('comm_category')}>
                <option value="">All</option><option value="call">Calls</option><option value="sms">SMS</option><option value="data">Data</option>
              </select>
            </Field>
            <DateRange value={form} onChange={setForm} />
            <div className="row"><button className="btn btn-primary" type="submit"><RefreshCw size={14} aria-hidden="true" /> Analyse</button></div>
          </div>
          {form.number.trim() && (
            <details className="more-filters">
              <summary>Behaviour settings</summary>
              <div className="filters">
                <Field label="Day starts at (hour)">
                  <input type="number" min="0" max="23" value={form.day_start_hour} onChange={set('day_start_hour')} />
                </Field>
                <Field label="Night starts at (hour)"><input type="number" min="1" max="24" value={form.night_start_hour} onChange={set('night_start_hour')} /></Field>
                <Field label="Compare by">
                  <select value={form.period} onChange={set('period')}><option value="week">Week</option><option value="month">Month</option></select>
                </Field>
              </div>
            </details>
          )}
        </form>
      </Card>
      <DataState {...q} onRetry={q.reload} isEmpty={(d) => d.totals.total_records === 0} emptyTitle="No records"
                 emptyText="No records match the selected number and time range.">
        {(d) => {
          const t = d.totals
          const du = d.duration
          const peaks = d.peaks
          const g = grain || (d.daily.length <= 31 ? 'day' : d.weekly.length <= 26 ? 'week' : 'month')
          const trend = g === 'day' ? { data: d.daily, label: 'Date' } : g === 'week' ? { data: d.weekly, label: 'Week starting' } : { data: d.monthly, label: 'Month' }
          return (
            <>
              <div className="grid grid-tiles">
                {volumeTiles(t).map((x) => <StatCard key={x.label} label={x.label} value={x.value} hint={x.hint} />)}
              </div>
              <div className="grid grid-tiles">
                <StatCard label="Total call duration" value={fmtDuration(du.total_call_duration_seconds)} />
                <StatCard label="Average call" value={fmtDuration(du.average_call_duration_seconds)} hint={`median ${fmtDuration(du.median_call_duration_seconds)}`} />
                <StatCard label="Longest call" value={fmtDuration(du.max_call_duration_seconds)} />
                <StatCard label={`Peak hour (${tzLabel()})`} value={peaks.peak_hours?.values.join(', ') || '—'}
                          hint={peaks.peak_hours ? `${peaks.peak_hours.count} records` : 'not enough data'} />
                <StatCard label="Peak day" value={peaks.peak_days?.values.join(', ') || '—'}
                          hint={peaks.peak_days ? `${peaks.peak_days.count} records` : 'not enough data'} />
                <StatCard label="Peak weekday" value={peaks.peak_weekdays?.values.join(', ') || '—'}
                          hint={peaks.peak_weekdays ? `${peaks.peak_weekdays.count} records` : 'not enough data'} />
              </div>
              <ChartCard title="Trend" data={trend.data} xKey="period" xLabel={trend.label} series={DIR_SERIES} stacked
                         note={g === 'day' ? 'Only days with records are shown.' : undefined}
                         toolbar={(
                           <div className="seg" role="group" aria-label="Group by">
                             {GRAINS.map(([id, text]) => (
                               <button key={id} type="button" className="btn btn-sm" aria-pressed={g === id} onClick={() => setGrain(id)}>{text}</button>
                             ))}
                           </div>
                         )} />
              <div className="grid grid-2">
                <ChartCard title={`Hour of day (${tzLabel()})`} data={d.hourly} xKey="label" xLabel="Hour" series={[{ key: 'total', label: 'Records' }]} />
                <ChartCard title="Day of week" data={peaks.weekday_distribution} xKey="weekday" xLabel="Weekday" series={[{ key: 'total', label: 'Records' }]} />
              </div>
              <div className="grid grid-2">
                <ChartCard title="Call duration distribution"
                           data={dist.data ? durationBuckets(dist.data.items) : []} xKey="label" xLabel="Duration"
                           series={[{ key: 'records', label: 'Records' }]}
                           note={dist.data ? `Based on ${Math.min(dist.data.items.length, 500)} of ${dist.data.total} matching records${dist.data.total > 500 ? ' (the 500 longest)' : ''}; records without a duration are not counted.`
                             : dist.error ? 'Distribution unavailable.' : 'Loading…'} />
                <ChartCard title="Daily call duration (seconds)" data={d.daily} xKey="period" xLabel="Date"
                         series={[{ key: 'duration_seconds', label: 'Duration (s)' }]} />
              </div>
              <Notes notes={[du.basis, ...(du.calls_missing_duration > 0 ? [`${du.calls_missing_duration} call(s) without a duration are left out of the duration figures.`] : []), ...d.notes]} />
            </>
          )
        }}
      </DataState>
      {applied.number.trim() ? (
        <BehaviourPanel caseId={caseId} number={applied.number.trim()} dayStartHour={dayStart} nightStartHour={nightStart} period={period}
                        startDate={applied.start_date} endDate={applied.end_date} />
      ) : (
        <Card title="Behaviour profile of a number">
          <p className="muted small">Day and night, weekday and weekend, unique contacts and descriptive findings. Pick a number, or type one above.</p>
          <SuggestedNumbers suggestions={active} onPick={(n) => { const next = { ...form, number: n }; setForm(next); setApplied(next) }} />
        </Card>
      )}
    </div>
  )
}
