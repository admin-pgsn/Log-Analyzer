import { api } from '../../api/cdr-search/client'
import { ChartCard, SplitBar } from './Charts'
import { Card, Disclaimer, EvidenceButton, StatCard } from './Common'
import { DataState } from './DataState'
import { useApi } from '../../hooks/cdr-search/useApi'
import { fmtDateTime, tzLabel } from '../../lib/cdr-search/format'
import type { BehaviourResponse } from '../../types/cdr-search/types'

interface BehaviourPanelProps {
  caseId: string
  number: string
  dayStartHour?: string | number
  nightStartHour?: string | number
  period?: string
  startDate?: string
  endDate?: string
}

/** Descriptive behaviour of one number (day/night, weekday/weekend, direction, unique contacts, findings). Shown inside Frequency & Behaviour. */
export default function BehaviourPanel({ caseId, number, dayStartHour, nightStartHour, period, startDate, endDate }: BehaviourPanelProps) {
  const params = { case_id: caseId, number, day_start_hour: dayStartHour, night_start_hour: nightStartHour, period, start_date: startDate, end_date: endDate }
  const q = useApi<BehaviourResponse>(() => api.behaviour(params), [caseId, number, dayStartHour, nightStartHour, period, startDate, endDate], { enabled: Boolean(caseId && number) })
  return (
    <section aria-label="Behaviour" data-section="behaviour">
      <h2 className="section-title">Behaviour of the number (times in {tzLabel()})</h2>
      <DataState {...q} onRetry={q.reload} isEmpty={(d) => d.totals.total_records === 0} emptyTitle="No records for this number">
          {(d) => (
            <>
              <Disclaimer>{d.data_sufficiency.message} {d.day_night_definition.description}</Disclaimer>
              <div className="grid grid-stats">
                <StatCard label="Records" value={d.totals.total_records} />
                <StatCard label="Active days" value={d.totals.active_days} />
                <StatCard label="Unique contacts" value={d.totals.unique_contacts} />
                <StatCard label="First record" value={fmtDateTime(d.totals.first_record_at)} />
                <StatCard label="Last record" value={fmtDateTime(d.totals.last_record_at)} />
              </div>
              <div className="grid grid-3">
                <Card title="Day vs night">
                  <SplitBar parts={[{ label: 'Day', value: d.day_vs_night.day }, { label: 'Night', value: d.day_vs_night.night }]} />
                  <EvidenceButton recordIds={d.day_vs_night.night_record_ids} count={d.day_vs_night.night} title="Night-time records" label="night records" />
                </Card>
                <Card title="Weekday vs weekend">
                  <SplitBar parts={[{ label: 'Weekday', value: d.weekday_vs_weekend.weekday }, { label: 'Weekend', value: d.weekday_vs_weekend.weekend }]} />
                  <EvidenceButton recordIds={d.weekday_vs_weekend.weekend_record_ids} count={d.weekday_vs_weekend.weekend} title="Weekend records" label="weekend records" />
                </Card>
                <Card title="Incoming vs outgoing">
                  <SplitBar parts={[{ label: 'Outgoing', value: d.direction_distribution.outgoing },
                    { label: 'Incoming', value: d.direction_distribution.incoming }, { label: 'Unknown', value: d.direction_distribution.unknown }]} />
                </Card>
              </div>
              <Card title="Findings">
                <ul className="notes" style={{ fontSize: 13 }}>{d.findings.map((f) => <li key={f.finding}>{f.finding}</li>)}</ul>
              </Card>
              <div className="grid grid-2">
                <ChartCard title={`Hourly distribution (${tzLabel()})`} data={d.hourly} xKey="label" xLabel="Hour" series={[{ key: 'total', label: 'Records' }]} />
                <ChartCard title="Day of week" data={d.weekday_distribution} xKey="weekday" xLabel="Weekday" series={[{ key: 'total', label: 'Records' }]} />
              </div>
              <ChartCard title="Daily activity" kind="line" data={d.daily} xKey="date" xLabel="Date"
                         series={[{ key: 'outgoing', label: 'Outgoing' }, { key: 'incoming', label: 'Incoming' }, { key: 'unknown_direction', label: 'Unknown direction' }]} />
              <div className="grid grid-2">
                <ChartCard title={`Per ${d.period} (period starting)`} data={d.period_comparison} xKey="period_start" xLabel="Period"
                           series={[{ key: 'total', label: 'Records' }]} />
                <Card title="Call types">
                  <table className="table"><thead><tr><th scope="col">Call type (as recorded)</th><th scope="col" className="num">Records</th></tr></thead>
                    <tbody>{d.call_type_distribution.map((c) => <tr key={c.call_type}><td>{c.call_type}</td><td className="num">{c.total}</td></tr>)}</tbody></table>
                </Card>
              </div>
              <Card title={`Period-to-period comparison (${d.period})`}>
                <div className="table-wrap">
                  <table className="table">
                    <thead><tr><th scope="col">Period starting</th><th scope="col" className="num">Records</th><th scope="col" className="num">Out</th>
                      <th scope="col" className="num">In</th><th scope="col" className="num">Contacts</th><th scope="col" className="num">Change</th></tr></thead>
                    <tbody>{d.period_comparison.map((p) => (
                      <tr key={p.period_start}><td>{p.period_start}</td><td className="num">{p.total}</td><td className="num">{p.outgoing}</td>
                        <td className="num">{p.incoming}</td><td className="num">{p.unique_contacts}</td>
                        <td className="num">{p.change_from_previous === null ? '—' : p.change_pct === null ? `+${p.change_from_previous} (from 0)` : `${p.change_pct > 0 ? '+' : ''}${p.change_pct}%`}</td></tr>
                    ))}</tbody>
                  </table>
                </div>
              </Card>
            </>
          )}
        </DataState>
    </section>
  )
}
