import type { ReactNode } from 'react'
import { X } from 'lucide-react'
import { api } from '../../api/cdr-search/client'
import { useCase } from '../../state/cdr-search/CaseContext'
import { useApi } from '../../hooks/cdr-search/useApi'
import { dash, directionLabel, fmtDateTime, fmtDuration } from '../../lib/cdr-search/format'
import { DataState } from './DataState'
import type { CdrRecordDetail } from '../../types/cdr-search/types'

/** A field of the details list: a record key, or a function that builds the value. */
type FieldSource = string | ((r: CdrRecordDetail) => ReactNode)

const FIELDS: Array<[string, FieldSource]> = [
  ['Record ID', 'record_id'], ['Case', 'case_id'], ['Import', 'import_id'],
  ['A-party (as recorded)', 'a_party'],
  ['A-party (canonical np-msisdn.v1)', (r) => r.a_party_canonical ?? 'No canonical number'],
  ['B-party (as recorded)', 'b_party'],
  ['B-party (canonical np-msisdn.v1)', (r) => r.b_party_canonical ?? 'No canonical number'],
  ['Call type', 'call_type'], ['Direction (rel. A-party)', (r) => directionLabel(r.direction)],
  ['Category', 'comm_category'], ['Originator', 'originator'], ['Recipient', 'recipient'],
  ['Start', (r) => fmtDateTime(r.start_timestamp)],
  ['End', (r) => (r.end_timestamp ? fmtDateTime(r.end_timestamp) : 'Not derivable (start in UTC or duration missing)')],
  ['Duration', (r) => fmtDuration(r.duration_seconds)],
  ['IMEI', 'imei'], ['IMSI', 'imsi'], ['Cell ID', 'cell_id'], ['LAC', 'lac'],
  ['Network', 'network_type'], ['Operator', 'source_operator'], ['Source file', 'source_file'],
  ['Ingested', (r) => fmtDateTime(r.ingested_at)],
]

/** Detail panel. Loads the full record (an audited record-access event). */
/** A long record id (UUID) is shortened in headings; the full id stays in the details list. */
export const shortId = (id: string | number): string => (String(id).length > 12 ? String(id).slice(0, 8) : String(id))

export default function RecordDetails({ recordId, onClose }: { recordId: string; onClose: () => void }) {
  const { caseId } = useCase()
  const q = useApi<CdrRecordDetail>(() => api.record(caseId, recordId), [caseId, recordId])
  return (
    <aside className="details" aria-label={`Record ${recordId} details`}>
      <header className="details-head">
        <h3 title={String(recordId)}>Record {shortId(recordId)}</h3>
        <button className="btn btn-icon" onClick={onClose} aria-label="Close details"><X size={16} /></button>
      </header>
      <DataState {...q}>
        {(r) => (
          <>
            <dl className="kv">
              {FIELDS.map(([label, f]) => (
                <div key={label}><dt>{label}</dt><dd>{typeof f === 'function' ? f(r) : dash((r as unknown as Record<string, ReactNode>)[f])}</dd></div>
              ))}
            </dl>
            <h4>Original source values</h4>
            {r.source_row
              ? <pre className="source-row">{JSON.stringify(r.source_row, null, 2)}</pre>
              : <p className="muted">The original row was not captured for this record (imported before provenance capture).</p>}
          </>
        )}
      </DataState>
    </aside>
  )
}
