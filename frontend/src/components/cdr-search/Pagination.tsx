import { ChevronLeft, ChevronRight } from 'lucide-react'
import { fmtNumber } from '../../lib/cdr-search/format'

interface PaginationProps {
  page: number
  totalPages: number
  total: number
  pageSize: number
  onPage: (page: number) => void
  onPageSize?: (size: number) => void
}

export default function Pagination({ page, totalPages, total, pageSize, onPage, onPageSize }: PaginationProps) {
  const from = total ? (page - 1) * pageSize + 1 : 0
  const to = Math.min(page * pageSize, total)
  return (
    <nav className="pagination" aria-label="Pagination">
      <span className="muted">{fmtNumber(from)}–{fmtNumber(to)} of {fmtNumber(total)} records</span>
      <div className="row">
        {onPageSize && (
          <label className="inline">Rows
            <select value={pageSize} onChange={(e) => onPageSize(Number(e.target.value))}>
              {[10, 25, 50, 100, 250].map((n) => <option key={n} value={n}>{n}</option>)}
            </select>
          </label>
        )}
        <button className="btn btn-sm" disabled={page <= 1} onClick={() => onPage(page - 1)} aria-label="Previous page">
          <ChevronLeft size={14} aria-hidden="true" />
        </button>
        <span>Page {page} of {Math.max(totalPages, 1)}</span>
        <button className="btn btn-sm" disabled={page >= totalPages} onClick={() => onPage(page + 1)} aria-label="Next page">
          <ChevronRight size={14} aria-hidden="true" />
        </button>
      </div>
    </nav>
  )
}
