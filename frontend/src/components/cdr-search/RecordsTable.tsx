import type { ReactNode } from 'react'
import { ArrowDown, ArrowUp, ArrowUpDown } from 'lucide-react'
import { dash, directionLabel, fmtDateTime, fmtDuration } from '../../lib/cdr-search/format'
import type { CdrRecord } from '../../types/cdr-search/types'

export interface RecordColumn {
  key: string
  label: string
  /** Name of the sort field; no value = not sortable. */
  sort?: string
  render?: (r: CdrRecord) => ReactNode
  num?: boolean
}

export const COLUMNS: RecordColumn[] = [
  { key: 'a_party', label: 'A-party', sort: 'a_party' },
  { key: 'b_party', label: 'B-party', sort: 'b_party' },
  { key: 'call_type', label: 'Call type', sort: 'call_type', render: (r) => <CallType r={r} /> },
  { key: 'start_timestamp', label: 'Start', sort: 'start_timestamp', render: (r) => fmtDateTime(r.start_timestamp) },
  { key: 'end_timestamp', label: 'End', render: (r) => (r.end_timestamp ? fmtDateTime(r.end_timestamp) : <span className="muted" title="End = start + duration. Not derivable: the start in UTC or the duration is missing.">n/a</span>) },
  { key: 'duration_seconds', label: 'Duration', sort: 'duration_seconds', render: (r) => fmtDuration(r.duration_seconds), num: true },
  { key: 'imei', label: 'IMEI', sort: 'imei' },
  { key: 'imsi', label: 'IMSI', sort: 'imsi' },
  { key: 'cell_id', label: 'Tower (Cell ID)', sort: 'cell_id' },
  { key: 'lac', label: 'LAC', sort: 'lac' },
  { key: 'network_type', label: 'Network', sort: 'network_type' },
  { key: 'source_operator', label: 'Operator', sort: 'source_operator' },
  { key: 'evidence_ref', label: 'Evidence ref', render: (r) => (r.source_file
    ? <span className="evidence-ref" title={`Record ${r.record_id}`}>{r.source_file}{r.source_row_number != null ? ` · row ${r.source_row_number}` : ''}</span>
    : <span className="muted" title="No source file reference for this record">—</span>) },
]

/** Call type; the direction is shown once: as the badge alone when it is the call type itself, otherwise next to it. */
function CallType({ r }: { r: CdrRecord }) {
  const dir = r.direction ? directionLabel(r.direction) : null
  const same = dir && String(r.call_type || '').toLowerCase() === dir.toLowerCase()
  return (
    <>
      {!same && dash(r.call_type)}
      {dir && <span className={`tag tag-${r.direction.toLowerCase()}`}>{dir}</span>}
    </>
  )
}

function SortIcon({ active, order }: { active: boolean; order?: string }) {
  if (!active) return <ArrowUpDown size={12} aria-hidden="true" className="muted" />
  return order === 'asc' ? <ArrowUp size={12} aria-hidden="true" /> : <ArrowDown size={12} aria-hidden="true" />
}

interface RecordsTableProps {
  rows: CdrRecord[]
  sortBy?: string
  sortOrder?: string
  onSort?: (field: string) => void
  onSelect?: (row: CdrRecord) => void
  selectedId?: string | null
  caption?: string
}

/** Presentational table of CDR records with sortable headers. */
export default function RecordsTable({ rows, sortBy, sortOrder, onSort, onSelect, selectedId, caption }: RecordsTableProps) {
  return (
    <div className="table-wrap">
      <table className="table">
        {caption && <caption className="sr-only">{caption}</caption>}
        <thead>
          <tr>
            {COLUMNS.map((c) => {
              const active = sortBy === c.sort
              return (
                <th key={c.key} scope="col" className={c.num ? 'num' : undefined}
                    aria-sort={active ? (sortOrder === 'asc' ? 'ascending' : 'descending') : undefined}>
                  {c.sort && onSort ? (
                    <button className="th-sort" onClick={() => onSort(c.sort as string)}>
                      {c.label} <SortIcon active={active} order={sortOrder} />
                    </button>
                  ) : c.label}
                </th>
              )
            })}
          </tr>
        </thead>
        <tbody>
          {rows.map((r) => (
            <tr key={r.record_id} className={selectedId === r.record_id ? 'selected' : undefined}
                onClick={onSelect ? () => onSelect(r) : undefined}
                onKeyDown={onSelect ? (e) => { if (e.key === 'Enter') onSelect(r) } : undefined}
                tabIndex={onSelect ? 0 : undefined}>
              {COLUMNS.map((c) => (
                <td key={c.key} className={c.num ? 'num' : undefined}>
                  {c.render ? c.render(r) : dash((r as unknown as Record<string, ReactNode>)[c.key])}
                </td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  )
}
