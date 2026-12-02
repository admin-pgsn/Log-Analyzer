import { useState } from 'react'
import { X } from 'lucide-react'
import { api } from '../../api/cdr-search/client'
import { useCase } from '../../state/cdr-search/CaseContext'
import { useApi } from '../../hooks/cdr-search/useApi'
import { DataState } from './DataState'
import RecordDetails from './RecordDetails'
import RecordsTable from './RecordsTable'
import type { EvidenceRequest, Params, SearchResponse } from '../../types/cdr-search/types'

/** Modal drawer listing the CDR records that support a finding. */
export default function RecordsDrawer({ request, onClose }: { request: EvidenceRequest; onClose: () => void }) {
  const { caseId } = useCase()
  const [selected, setSelected] = useState<string | null>(null)
  const ids = request.recordIds || []
  const params: Params = request.filters
    ? { case_id: caseId, page_size: 500, sort_order: 'asc', ...request.filters }
    : { case_id: caseId, record_ids: ids.slice(0, 1000).join(','), page_size: 500, sort_order: 'asc' }
  const q = useApi<SearchResponse>(() => api.search(params), [caseId, JSON.stringify(params)])

  return (
    <div className="drawer-backdrop" onClick={onClose}>
      <div className="drawer" role="dialog" aria-modal="true" aria-label={request.title}
           onClick={(e) => e.stopPropagation()}>
        <header className="details-head">
          <div>
            <h3>{request.title || 'Supporting records'}</h3>
            {request.subtitle && <p className="muted">{request.subtitle}</p>}
          </div>
          <button className="btn btn-icon" onClick={onClose} aria-label="Close"><X size={16} /></button>
        </header>
        <DataState {...q} isEmpty={(d) => d.total === 0} emptyTitle="No records">
          {(d) => (
            <>
              <p className="muted">
                {d.total} supporting record(s){d.total > d.items.length ? `, showing first ${d.items.length}` : ''}.
                {request.truncatedNote ? ` ${request.truncatedNote}` : ''}
              </p>
              <RecordsTable rows={d.items} onSelect={(r) => setSelected(r.record_id)} selectedId={selected}
                            caption="Supporting records" />
            </>
          )}
        </DataState>
        {selected && <RecordDetails recordId={selected} onClose={() => setSelected(null)} />}
      </div>
    </div>
  )
}
