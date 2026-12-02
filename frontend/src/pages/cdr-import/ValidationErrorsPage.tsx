import { Download } from "lucide-react";
import { useMemo, useState } from "react";
import { useParams } from "react-router";

import {
  Card, DemoDataNotice, Loading, NotFound, PageHeader, Pagination, SearchInput, SeverityBadge,
} from "../../components/cdr-import/ui";
import { useAsync } from "../../hooks/cdr-import/useAsync";
import { errorMessage } from "../../api/cdr-import/apiClient";
import { useDebounced } from "../../hooks/cdr-import/useDebounced";
import {
  IS_DEMO_DATA, exportValidationIssues, getErrorSummary, getImport, searchValidationIssues,
} from "../../api/cdr-import/importsService";
import type { ValidationIssue } from "../../types/cdr-import/api";
import { shortId } from "../../lib/cdr-import/format";

const PAGE_SIZE = 15;

function toCsv(rows: ValidationIssue[], fileNames: Map<string, string>): string {
  const quote = (v: unknown) => `"${String(v ?? "").replace(/"/g, '""')}"`;
  const header = ["file", "row", "field", "source_column", "original_value", "code", "severity", "reason"];
  const lines = rows.map((r) => [fileNames.get(r.source_file_id), r.source_row_number, r.field_name,
    r.source_column, r.source_value, r.error_code, r.severity, r.message].map(quote).join(","));
  return [header.join(","), ...lines].join("\n");
}

export function ValidationErrorsPage() {
  const { importId = "" } = useParams();
  const { data: batch, loading: loadingBatch } = useAsync(() => getImport(importId), [importId]);
  const [search, setSearch] = useState("");
  const [fileId, setFileId] = useState("");
  const [severity, setSeverity] = useState("");
  const [code, setCode] = useState("");
  const [page, setPage] = useState(0);
  const [exportError, setExportError] = useState<string | null>(null);
  const term = useDebounced(search);
  // Filtering and pagination run in PostgreSQL (GET /imports/{id}/errors).
  const { data: pageData, loading, error } = useAsync(() => searchValidationIssues(importId, {
    sourceFileId: fileId, severity, errorCode: code, q: term, limit: PAGE_SIZE, offset: page * PAGE_SIZE,
  }), [importId, fileId, severity, code, term, page]);
  const { data: summary } = useAsync(() => getErrorSummary(importId), [importId]);

  const fileNames = useMemo(
    () => new Map((batch?.files ?? []).map((f) => [f.source_file_id, f.original_filename])),
    [batch],
  );
  const codes = useMemo(() => [...new Set((summary?.by_code ?? []).map((c) => c.error_code))].sort(), [summary]);
  const visible = pageData?.items ?? [];
  const total = pageData?.total ?? 0;

  if ((loading && !pageData) || loadingBatch) return <Loading />;
  if (!batch) return <NotFound what="Import" />;

  const update = (setter: (v: string) => void) => (v: string) => { setter(v); setPage(0); };

  async function exportCsv() {
    setExportError(null);
    let blob: Blob;
    try {
      // API mode: the server export (all findings for the chosen file/severity, formula-safe).
      blob = IS_DEMO_DATA
        ? new Blob([toCsv(visible, fileNames)], { type: "text/csv;charset=utf-8" })
        : await exportValidationIssues(importId, { severity: severity || undefined, sourceFileId: fileId || undefined,
                                                  errorCode: code || undefined, q: term || undefined });
    } catch (error) {
      setExportError(errorMessage(error));
      return;
    }
    const url = URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = url;
    link.download = `validation-errors-${shortId(importId)}.csv`;
    link.click();
    URL.revokeObjectURL(url);
  }

  return (
    <>
      <PageHeader
        title="Row-level Validation Errors"
        description={<>Import <code>{shortId(batch.import_id)}</code> · Case {batch.case_id} · rejected rows and file-level warnings</>}
        crumbs={[{ label: "Data Import" }, { label: "Import History", to: "/imports" },
          { label: shortId(batch.import_id), to: `/imports/${batch.import_id}` }, { label: "Errors" }]}
        actions={<button className="btn" disabled={total === 0} onClick={exportCsv}><Download size={15} />Export CSV</button>}
      />
      <DemoDataNotice />
      {error && <div className="notice notice-danger" role="alert" style={{ marginBottom: 18 }}><span><strong>Could not load errors.</strong> {error}</span></div>}
      {exportError && <div className="notice notice-danger" role="alert" style={{ marginBottom: 18 }}><span><strong>Export failed.</strong> {exportError}</span></div>}

      <Card flush>
        <div className="filters">
          <SearchInput value={search} onChange={update(setSearch)} placeholder="Search row, field, value or reason" />
          <select aria-label="File" className="select select-sm" value={fileId} onChange={(e) => update(setFileId)(e.target.value)}>
            <option value="">All files</option>
            {batch.files.map((f) => <option key={f.source_file_id} value={f.source_file_id}>{f.original_filename}</option>)}
          </select>
          <select aria-label="Severity" className="select select-sm" value={severity} onChange={(e) => update(setSeverity)(e.target.value)}>
            <option value="">All severities</option>
            <option value="error">Errors</option>
            <option value="warning">Warnings</option>
          </select>
          <select aria-label="Error code" className="select select-sm" value={code} onChange={(e) => update(setCode)(e.target.value)}>
            <option value="">All error codes</option>
            {codes.map((c) => <option key={c} value={c}>{c}</option>)}
          </select>
        </div>
        {total === 0 ? (
          <div className="empty">{summary?.total ? "No errors match the filters." : "No validation errors for this import."}</div>
        ) : (
          <div className="table-wrap">
            <table className="table">
              <thead>
                <tr><th className="num">Row</th><th>Field</th><th>Source column</th><th>Original value</th>
                  <th>Reason</th><th>Code</th><th>Severity</th><th>File</th></tr>
              </thead>
              <tbody>
                {visible.map((issue) => (
                  <tr key={issue.id}>
                    <td className="num">{issue.source_row_number ?? <span className="cell-muted">file</span>}</td>
                    <td>{issue.field_name ? <code>{issue.field_name}</code> : <span className="cell-muted">—</span>}</td>
                    <td>{issue.source_column ?? <span className="cell-muted">—</span>}</td>
                    <td className="mono" style={{ whiteSpace: "nowrap" }}>{issue.source_value ?? <span className="cell-muted">—</span>}</td>
                    <td style={{ minWidth: 240 }}>{issue.message}</td>
                    <td><span className="badge tone-neutral">{issue.error_code}</span></td>
                    <td><SeverityBadge severity={issue.severity} /></td>
                    <td className="cell-muted">{fileNames.get(issue.source_file_id) ?? "—"}</td>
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
