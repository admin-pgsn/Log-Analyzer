import { Activity, Clock, CircleQuestionMark, MapPin, PhoneIncoming, PhoneOutgoing, Smartphone, Timer, Users } from 'lucide-react'
import { Link } from 'react-router'
import { api } from '../../api/cdr-search/client'
import { ChartCard } from '../../components/cdr-search/Charts'
import { Card, EvidenceButton, KpiCard, PageHeader } from '../../components/cdr-search/Common'
import { DataState, NeedCase } from '../../components/cdr-search/DataState'
import { SeverityBadge } from './Anomalies'
import { useCase } from '../../state/cdr-search/CaseContext'
import { useApi } from '../../hooks/cdr-search/useApi'
import { fmtDateTime, fmtDuration, tzLabel } from '../../lib/cdr-search/format'
import type { AnomaliesResponse, FrequencyResponse, SummaryResponse, TopContactsResponse } from '../../types/cdr-search/types'

export default function Dashboard() {
  const { caseId } = useCase()
  const on = { enabled: Boolean(caseId) }
  const summary = useApi<SummaryResponse>(() => api.summary({ case_id: caseId }), [caseId], on)
  const freq = useApi<FrequencyResponse>(() => api.frequency({ case_id: caseId }), [caseId], on)
  const top = useApi<TopContactsResponse>(() => api.topContacts({ case_id: caseId, limit: 8 }), [caseId], on)
  const anomalies = useApi<AnomaliesResponse>(() => api.anomalies({ case_id: caseId }), [caseId], on)

  const peaks = freq.data?.peaks
  if (!caseId) return <><PageHeader title="Dashboard" /><NeedCase /></>
  return (
    <div className="stack">
      <PageHeader title="Dashboard" description={`Overview of case ${caseId}.`} />
      <DataState {...summary} isEmpty={(d) => d.summary.total_records === 0} emptyTitle="No records in this case">
        {({ summary: s }) => (
          <>
            <div className="grid grid-kpi-9">
              <KpiCard icon={Activity} label="Total CDR records" value={s.total_records}
                       hint={`${fmtDateTime(s.first_record_at)} → ${fmtDateTime(s.last_record_at)}`} />
              <KpiCard icon={Users} label="Unique contacts" value={s.unique_numbers} hint="distinct phone numbers" />
              <KpiCard icon={MapPin} label="Active towers" value={s.unique_cells} hint="distinct cell towers" />
              <KpiCard icon={Clock} label="Peak activity period"
                       value={peaks?.peak_hours?.values?.join(', ') || '—'}
                       hint={peaks?.peak_days?.values?.length ? `busiest day ${peaks.peak_days.values[0]} (${tzLabel()})` : `hour of day (${tzLabel()})`} />
              <KpiCard icon={Smartphone} label="Devices and SIMs" value={`${s.unique_imeis ?? '—'} IMEIs`}
                       hint={`${s.unique_imsis ?? '—'} SIMs (IMSI)`} />
              <KpiCard icon={PhoneOutgoing} label="Outgoing records" value={s.outgoing_records} hint="relative to A-party" />
              <KpiCard icon={PhoneIncoming} label="Incoming records" value={s.incoming_records} hint="relative to A-party" />
              <KpiCard icon={CircleQuestionMark} label="Unknown direction" value={s.unknown_direction_records} hint="direction not recorded" />
              <KpiCard icon={Timer} label="Total duration" value={fmtDuration(s.total_duration_seconds)} hint="of all calls" />
            </div>
          </>
        )}
      </DataState>

      <div className="grid grid-2">
        <DataState {...freq}>
          {(f) => (
            <ChartCard title="Daily communication" kind="bar" stacked data={f.daily} xKey="period" xLabel={`Date (${tzLabel()})`}
                       note="Only days with records are shown."
                       series={[{ key: 'outgoing', label: 'Outgoing' }, { key: 'incoming', label: 'Incoming' },
                                { key: 'unknown_direction', label: 'Unknown direction' }]} />
          )}
        </DataState>
        {(freq.data?.hourly?.length ?? 0) > 0 && (
          <ChartCard title={`Activity by hour of day (${tzLabel()})`} data={freq.data?.hourly} xKey="label" xLabel="Hour"
                     series={[{ key: 'total', label: 'Records' }]} />
        )}
        <Card title="Most active numbers" actions={<Link to="/contacts">Open</Link>}>
          <DataState {...top} isEmpty={(d) => !d.contacts.length} emptyTitle="No contacts">
            {(d) => (
              <div className="table-wrap">
                <table className="table">
                  <thead><tr><th scope="col">Number</th><th scope="col" className="num">Records</th>
                    <th scope="col" className="num">Out</th><th scope="col" className="num">In</th><th scope="col">Evidence</th></tr></thead>
                  <tbody>{d.contacts.map((c) => (
                    <tr key={c.contact_number}><td className="mono">{c.contact_number}</td><td className="num">{c.total_count}</td>
                      <td className="num">{c.outgoing_count}</td><td className="num">{c.incoming_count}</td>
                      <td><EvidenceButton recordIds={c.supporting_record_ids} count={c.total_count}
                                          title={`Records involving ${c.contact_number}`} /></td></tr>
                  ))}</tbody>
                </table>
              </div>
            )}
          </DataState>
        </Card>
      </div>

      <Card title="Recent analytical findings" actions={<Link to="/anomalies">All indicators</Link>}>
        <DataState {...anomalies} isEmpty={(d) => !d.findings.length} emptyTitle="No indicators raised"
                   emptyText="No rule-based indicator met its threshold for this case.">
          {(d) => (
            <div className="table-wrap">
              <table className="table">
                <thead><tr><th scope="col">Severity</th><th scope="col">Indicator</th><th scope="col">Observed</th><th scope="col">Evidence</th></tr></thead>
                <tbody>{d.findings.slice(0, 6).map((f) => (
                  <tr key={f.finding_id}><td><SeverityBadge severity={f.severity} /></td><td>{f.title}</td>
                    <td>{fmtDateTime(f.observation_start)}</td>
                    <td><EvidenceButton recordIds={f.supporting_record_ids} count={f.supporting_record_count} title={f.title} /></td></tr>
                ))}</tbody>
              </table>
            </div>
          )}
        </DataState>
      </Card>
    </div>
  )
}
