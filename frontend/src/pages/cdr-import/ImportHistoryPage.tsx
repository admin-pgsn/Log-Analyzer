import { Plus } from "lucide-react";
import { useState } from "react";
import { Link, useNavigate } from "react-router";

import { Card, DemoDataNotice, Loading, PageHeader, Pagination, SearchInput, StatusBadge } from "../../components/cdr-import/ui";
import { useAsync } from "../../hooks/cdr-import/useAsync";
import { useDebounced } from "../../hooks/cdr-import/useDebounced";
import { listImportOperators, searchImports } from "../../api/cdr-import/importsService";
import { useAppState } from "../../state/cdr-import/AppState";
import type { ImportStatus } from "../../types/cdr-import/api";
import { countsOverlap } from "../../lib/cdr-import/retryRequest";
import { formatDateTime, formatNumber, shortId, statusLabel } from "../../lib/cdr-import/format";

const STATUSES: ImportStatus[] = ["pending", "processing", "completed", "completed_with_errors", "failed"];
const PAGE_SIZE = 10;

export function ImportHistoryPage() {
  const navigate = useNavigate();
  const { selectedCase } = useAppState();
  const [search, setSearch] = useState("");
  const [status, setStatus] = useState("");
  const [operator, setOperator] = useState("");
  const [caseScope, setCaseScope] = useState<"selected" | "all">("selected");
  const [from, setFrom] = useState("");
  const [to, setTo] = useState("");
  const [page, setPage] = useState(0);
  const term = useDebounced(search);
  // Filtering and pagination run in PostgreSQL (GET /imports).
  const { data, loading, error } = useAsync(() => searchImports({
    caseId: caseScope === "selected" ? selectedCase || undefined : undefined, status, operator,
    createdFrom: from, createdTo: to, q: term, limit: PAGE_SIZE, offset: page * PAGE_SIZE,
  }), [caseScope, selectedCase, status, operator, from, to, term, page]);
  const { data: operators = [] } = useAsync(listImportOperators, []);
  const visible = data?.items ?? [];
  const total = data?.total ?? 0;
  const resetPage = <T,>(setter: (v: T) => void) => (value: T) => { setter(value); setPage(0); };

  return (
    <>
      <PageHeader
        title="Import History"
        description="All imports for your cases, newest first."
        crumbs={[{ label: "Data Import" }, { label: "Import History" }]}
        actions={<Link className="btn btn-primary" to="/upload"><Plus size={16} />New import</Link>}
      />
      <DemoDataNotice />

      <Card flush>
        <div className="filters">
          <SearchInput value={search} onChange={resetPage(setSearch)} placeholder="Search import ID or case" />
          <select aria-label="Case scope" className="select select-sm" value={caseScope}
                  onChange={(e) => resetPage(setCaseScope)(e.target.value as "selected" | "all")}>
            <option value="selected">Case: {selectedCase}</option>
            <option value="all">All my cases</option>
          </select>
          <select aria-label="Status" className="select select-sm" value={status}
                  onChange={(e) => resetPage(setStatus)(e.target.value)}>
            <option value="">All statuses</option>
            {STATUSES.map((s) => <option key={s} value={s}>{statusLabel(s)}</option>)}
          </select>
          <select aria-label="Operator" className="select select-sm" value={operator}
                  onChange={(e) => resetPage(setOperator)(e.target.value)}>
            <option value="">All operators</option>
            {operators.map((o) => <option key={o} value={o}>{o}</option>)}
          </select>
          <input aria-label="Created from" type="date" className="input input-sm" value={from}
                 onChange={(e) => resetPage(setFrom)(e.target.value)} />
          <input aria-label="Created to" type="date" className="input input-sm" value={to}
                 onChange={(e) => resetPage(setTo)(e.target.value)} />
        </div>
        {error && <div className="notice notice-danger" role="alert" style={{ margin: 12 }}><span><strong>Could not load imports.</strong> {error}</span></div>}
        {loading && !data ? <Loading /> : total === 0 ? (
          <div className="empty">No imports match the filters.</div>
        ) : (
          <div className="table-wrap">
            <table className="table">
              <thead>
                <tr><th>Import ID</th><th>Case</th><th>Operator</th><th>Created</th><th className="num">Files</th>
                  <th className="num">Rows</th><th className="num">Accepted</th><th className="num">Rejected</th>
                  <th className="num">Duplicates</th><th>Status</th></tr>
              </thead>
              <tbody>
                {visible.map((item) => (
                  <tr key={item.import_id} className="clickable" tabIndex={0}
                      onClick={() => navigate(`/imports/${item.import_id}`)}
                      onKeyDown={(e) => e.key === "Enter" && navigate(`/imports/${item.import_id}`)}>
                    <td><Link to={`/imports/${item.import_id}`} onClick={(e) => e.stopPropagation()}>
                      <code>{shortId(item.import_id)}</code></Link></td>
                    <td>{item.case_id}</td>
                    <td className={item.operator ? undefined : "cell-muted"}>{item.operator ?? "—"}</td>
                    <td>{formatDateTime(item.created_at)}</td>
                    <td className="num">{item.file_count}</td>
                    <td className="num">{formatNumber(item.total_rows)}</td>
                    <td className="num">{formatNumber(item.accepted_rows)}</td>
                    <td className="num">{formatNumber(item.rejected_rows)}</td>
                    <td className="num">{formatNumber(item.duplicate_rows)}
                      {countsOverlap(item) && (
                        <span className="badge tone-neutral" style={{ marginLeft: 6 }}
                              title="Recorded before 2026-11-08: duplicates were also counted as accepted (earlier rule). Shown as recorded.">
                          legacy count
                        </span>)}
                    </td>
                    <td><StatusBadge status={item.status} /></td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
        <Pagination page={page} pageSize={PAGE_SIZE} total={total} onPage={setPage} />
      </Card>
    </>
  );
}
