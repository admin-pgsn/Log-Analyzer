import { useMemo, useState, type ChangeEvent } from 'react'
import { Download, MapPin, RotateCcw, Search as SearchIcon } from 'lucide-react'
import { api, errorMessage } from '../../api/cdr-search/client'
import { Card, DateRange, Field, PageHeader } from '../../components/cdr-search/Common'
import { NumberInput, useActiveNumbers } from '../../components/cdr-search/NumberPicker'
import { DataState, NeedCase } from '../../components/cdr-search/DataState'
import Pagination from '../../components/cdr-search/Pagination'
import RecordDetails from '../../components/cdr-search/RecordDetails'
import RecordsTable from '../../components/cdr-search/RecordsTable'
import { useCase } from '../../state/cdr-search/CaseContext'
import { useApi } from '../../hooks/cdr-search/useApi'
import type { FilterOptions, GeoStatus, SearchResponse } from '../../types/cdr-search/types'

/** The search form: every filter is text until it is sent (the geographic ones only appear when that service is available). */
export type SearchFilters = Record<string, string>

export const EMPTY_FILTERS: SearchFilters = {
  number: '', number_match: 'partial', party_role: 'any', imei: '', imsi: '', call_type: '', direction: '',
  comm_category: '', cell_id: '', lac: '', network_type: '', operator: '', start_date: '', end_date: '',
}

const MORE_KEYS = ['number_match', 'direction', 'call_type', 'comm_category', 'imei', 'imsi', 'cell_id', 'lac', 'network_type', 'operator']

const LABELS: Record<string, string> = {
  number: 'Number', number_match: 'Match', party_role: 'Party', imei: 'IMEI', imsi: 'IMSI', call_type: 'Call type',
  direction: 'Direction', comm_category: 'Category', cell_id: 'Tower', lac: 'LAC', network_type: 'Network',
  operator: 'Operator', start_date: 'From', end_date: 'To',
}

interface SortState {
  by: string
  order: 'asc' | 'desc'
}

/** Reusable search results panel (table + pagination + sorting + details). */
export function SearchResults({ caseId, filters }: { caseId: string; filters: SearchFilters }) {
  const [page, setPage] = useState(1)
  const [pageSize, setPageSize] = useState(25)
  const [sort, setSort] = useState<SortState>({ by: 'start_timestamp', order: 'desc' })
  const [selected, setSelected] = useState<string | null>(null)
  const key = JSON.stringify(filters)
  const params = useMemo(() => ({ ...filters, case_id: caseId, page, page_size: pageSize, sort_by: sort.by, sort_order: sort.order }),
    [key, caseId, page, pageSize, sort]) // eslint-disable-line react-hooks/exhaustive-deps
  const q = useApi<SearchResponse>(() => api.search(params), [params])
  const [exportError, setExportError] = useState<string | null>(null)

  // Reset to page 1 when filters change.
  const [lastKey, setLastKey] = useState(key)
  if (key !== lastKey) { setLastKey(key); setPage(1) }

  const onSort = (by: string) => setSort((s) => ({ by, order: s.by === by && s.order === 'desc' ? 'asc' : 'desc' }))
  const doExport = async () => {
    setExportError(null)
    try {
      const resp = await api.exportCsv({ ...filters, case_id: caseId, sort_by: sort.by, sort_order: sort.order })
      const url = URL.createObjectURL(resp.data)
      const a = document.createElement('a')
      a.href = url; a.download = `cdr_${caseId}_export.csv`; a.click()
      URL.revokeObjectURL(url)
    } catch (e) { setExportError(errorMessage(e)) }
  }

  return (
    <Card title="Results" actions={
      <button className="btn btn-sm" onClick={doExport} disabled={!q.data?.total}><Download size={14} aria-hidden="true" /> Export CSV</button>
    }>
      {exportError && <p className="error-inline" role="alert">{exportError}</p>}
      <div className={`split-view ${selected ? 'with-details' : ''}`}>
        <div>
          <DataState {...q} onRetry={q.reload} isEmpty={(d) => d.total === 0} emptyTitle="No matching records"
                     emptyText="Adjust or reset the filters.">
            {(d) => (
              <>
                <RecordsTable rows={d.items} sortBy={sort.by} sortOrder={sort.order} onSort={onSort}
                              onSelect={(r) => setSelected(r.record_id)} selectedId={selected} caption="CDR search results" />
                <Pagination page={d.page} totalPages={d.total_pages} total={d.total} pageSize={d.page_size}
                            onPage={setPage} onPageSize={(n) => { setPageSize(n); setPage(1) }} />
              </>
            )}
          </DataState>
        </div>
        {selected && <RecordDetails recordId={selected} onClose={() => setSelected(null)} />}
      </div>
    </Card>
  )
}

export function ActiveFilters({ filters }: { filters: SearchFilters }) {
  const active = Object.entries(filters).filter(([k, v]) => v && !(k === 'number_match' && !filters.number)
    && !(k === 'party_role' && v === 'any') && !(k === 'number_match' && v === 'partial'))
  if (!active.length) return <p className="muted small">No filters applied – showing all records in the case.</p>
  return (
    <div className="chips" aria-label="Active filters">
      {active.map(([k, v]) => <span key={k} className="chip">{LABELS[k] || k}: {v}</span>)}
    </div>
  )
}

// The geographic area search lives in the location module (Map & Location > Geographic search).
const D3_ORIGIN = (import.meta.env.VITE_D3_ORIGIN || 'http://127.0.0.1:55483').replace(/\/$/, '')

export default function Search() {
  const { caseId } = useCase()
  const [form, setForm] = useState<SearchFilters>(EMPTY_FILTERS)
  const [applied, setApplied] = useState<SearchFilters>(EMPTY_FILTERS)
  const opts = useApi<FilterOptions>(() => api.filterOptions(caseId), [caseId], { enabled: Boolean(caseId) })
  const geo = useApi<GeoStatus>(() => api.geoStatus(), [])
  const active = useActiveNumbers(caseId)
  const [moreOpen, setMoreOpen] = useState(false)
  const set = (k: string) => (e: ChangeEvent<HTMLInputElement | HTMLSelectElement>) => setForm({ ...form, [k]: e.target.value })

  if (!caseId) return <><PageHeader title="Advanced Search" /><NeedCase /></>
  const o: Partial<FilterOptions> = opts.data || {}
  const moreCount = MORE_KEYS.filter((k) => form[k] && !(k === 'number_match' && form[k] === 'partial')).length
  return (
    <div className="stack">
      <PageHeader title="Advanced Search" description="Search the CDR records of this case. With no filter, every record is listed." />
      <Card>
        <form onSubmit={(e) => { e.preventDefault(); setApplied(form) }}>
          <div className="filters">
            <Field label="Phone number">
              <NumberInput value={form.number} onChange={set('number')} suggestions={active} placeholder="e.g. 98765 or +91…" />
            </Field>
            <Field label="Party">
              <select value={form.party_role} onChange={set('party_role')}>
                <option value="any">A or B party</option><option value="a_party">A-party only</option><option value="b_party">B-party only</option>
              </select>
            </Field>
            <DateRange value={form} onChange={setForm} />
          </div>
          <details className="more-filters" open={moreOpen} onToggle={(e) => setMoreOpen(e.currentTarget.open)}>
            <summary>More filters{moreCount > 0 && <span className="count-badge">{moreCount}</span>}</summary>
            <div className="filters">
              <Field label="Number match">
                <select value={form.number_match} onChange={set('number_match')}>
                  <option value="partial">Partial</option><option value="exact">Exact</option>
                </select>
              </Field>
              <Field label="Direction" hint={form.number ? 'Outgoing: number is A-party · Incoming: number is B-party' : undefined}>
                <select value={form.direction} onChange={set('direction')}>
                  <option value="">Any</option><option value="incoming">Incoming</option>
                  <option value="outgoing">Outgoing</option><option value="unknown">Unknown</option>
                </select>
              </Field>
              <Field label="Call type">
                <select value={form.call_type} onChange={set('call_type')}>
                  <option value="">Any</option>{(o.call_type || []).map((v) => <option key={v}>{v}</option>)}
                </select>
              </Field>
              <Field label="Category">
                <select value={form.comm_category} onChange={set('comm_category')}>
                  <option value="">Any</option><option value="call">Call</option><option value="sms">SMS</option>
                  <option value="data">Data</option><option value="unknown">Unclassified</option>
                </select>
              </Field>
              <Field label="IMEI"><input value={form.imei} onChange={set('imei')} placeholder="15-digit handset id" /></Field>
              <Field label="IMSI"><input value={form.imsi} onChange={set('imsi')} placeholder="SIM id" /></Field>
              <Field label="Cell tower (Cell ID)"><input value={form.cell_id} onChange={set('cell_id')} /></Field>
              <Field label="LAC">
                <select value={form.lac} onChange={set('lac')}>
                  <option value="">Any</option>{(o.lac || []).map((v) => <option key={v}>{v}</option>)}
                </select>
              </Field>
              <Field label="Network type">
                <select value={form.network_type} onChange={set('network_type')}>
                  <option value="">Any</option>{(o.network_type || []).map((v) => <option key={v}>{v}</option>)}
                </select>
              </Field>
              <Field label="Operator">
                <select value={form.operator} onChange={set('operator')}>
                  <option value="">Any</option>{(o.operator || []).map((v) => <option key={v}>{v}</option>)}
                </select>
              </Field>
              {geo.data?.available && (
                <>
                  <Field label="Latitude" hint="Used for geographic search"><input type="number" step="any" value={form.geo_lat || ''} onChange={set('geo_lat')} /></Field>
                  <Field label="Longitude"><input type="number" step="any" value={form.geo_lon || ''} onChange={set('geo_lon')} /></Field>
                  <Field label="Radius (m)"><input type="number" min="1" value={form.geo_radius_m || ''} onChange={set('geo_radius_m')} /></Field>
                </>
              )}
            </div>
          </details>
          <div className="filter-actions">
            <button type="submit" className="btn btn-primary"><SearchIcon size={14} aria-hidden="true" /> Search</button>
            <button type="button" className="btn" onClick={() => { setForm(EMPTY_FILTERS); setApplied(EMPTY_FILTERS) }}>
              <RotateCcw size={14} aria-hidden="true" /> Reset
            </button>
            {!geo.data?.available && (
              <a className="link-plain" href={`${D3_ORIGIN}/cases/${encodeURIComponent(caseId)}/geo-search`} data-testid="geo-search-link">
                <MapPin size={14} aria-hidden="true" /> Search by area on the map
              </a>
            )}
          </div>
        </form>
        <ActiveFilters filters={applied} />
      </Card>
      <SearchResults caseId={caseId} filters={applied} />
    </div>
  )
}
