import { Activity, AlertTriangle, CheckCircle2, Copy, ListChecks, XCircle } from "lucide-react";
import { Link, useParams } from "react-router";

import { Card, DemoDataNotice, EvidencePanel, Loading, NotFound, PageHeader, StatCard, StatusBadge } from "../../components/cdr-import/ui";
import { useAsync } from "../../hooks/cdr-import/useAsync";
import { getImport } from "../../api/cdr-import/importsService";
import { formatBytes, formatDateTime, formatNumber, shortId } from "../../lib/cdr-import/format";

export function ImportDetailsPage() {
  const { importId = "" } = useParams();
  const { data: batch, loading } = useAsync(() => getImport(importId), [importId]);

  if (loading) return <Loading />;
  if (!batch) return <NotFound what="Import" />;

  return (
    <>
      <PageHeader
        title={`Import ${shortId(batch.import_id)}`}
        description={<>Case {batch.case_id} · created {formatDateTime(batch.created_at)}</>}
        crumbs={[{ label: "Data Import" }, { label: "Import History", to: "/imports" }, { label: "Details" }]}
        actions={<>
          <Link className="btn" to={`/imports/${batch.import_id}/progress`}><Activity size={15} />Progress</Link>
          <Link className="btn" to={`/imports/${batch.import_id}/errors`}><AlertTriangle size={15} />Validation errors</Link>
        </>}
      />
      <DemoDataNotice />

      <div className="stat-grid" style={{ marginBottom: 18 }}>
        <StatCard label="Rows processed" value={formatNumber(batch.total_rows)} icon={ListChecks} />
        <StatCard label="Accepted" value={formatNumber(batch.accepted_rows)} icon={CheckCircle2} tone="success" />
        <StatCard label="Rejected" value={formatNumber(batch.rejected_rows)} icon={XCircle} tone="danger" />
        <StatCard label="Duplicates" value={formatNumber(batch.duplicate_rows)} icon={Copy} tone="warning" />
        <StatCard label="Files" value={batch.file_count} icon={ListChecks} tone="neutral" />
      </div>

      <div style={{ marginBottom: 18 }}>
        <Card title="Evidence details" hint="Preserved original files; the hash proves they are unchanged">
          {batch.files.length === 0 ? <div className="empty">No evidence files for this import.</div> : (
            <div className="stack">
              {batch.files.map((file) => <EvidencePanel key={file.source_file_id} file={file} />)}
            </div>
          )}
        </Card>
      </div>

      <div className="grid grid-sidebar">
        <Card title="Files" flush>
          {batch.files.length === 0 ? <div className="empty">No file details available.</div> : (
            <div className="table-wrap">
              <table className="table">
                <thead>
                  <tr><th>File</th><th>Format</th><th className="num">Size</th><th>SHA-256</th>
                    <th className="num">Accepted</th><th className="num">Rejected</th><th>Status</th></tr>
                </thead>
                <tbody>
                  {batch.files.map((file) => (
                    <tr key={file.source_file_id}>
                      <td>
                        <div style={{ fontWeight: 500 }}>{file.original_filename}</div>
                        {file.error_message && (
                          <div style={{ color: "var(--danger)", fontSize: 12 }}>{file.error_code}: {file.error_message}</div>
                        )}
                        {file.duplicate_of_file_id && (
                          <div className="cell-muted" style={{ fontSize: 12 }}>Identical to an earlier file</div>
                        )}
                      </td>
                      <td>{file.file_format.toUpperCase()}</td>
                      <td className="num">{formatBytes(file.size_bytes)}</td>
                      <td><code title={file.sha256}>{file.sha256.slice(0, 12)}…</code></td>
                      <td className="num">{formatNumber(file.accepted_rows)}</td>
                      <td className="num">{formatNumber(file.rejected_rows)}</td>
                      <td><StatusBadge status={file.status} /></td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </Card>

        <Card title="Import summary" actions={<StatusBadge status={batch.status} />}>
          <dl className="kv">
            <dt>Import ID</dt><dd><code>{batch.import_id}</code></dd>
            <dt>Case</dt><dd>{batch.case_id}</dd>
            <dt>Created</dt><dd>{formatDateTime(batch.created_at)}</dd>
            <dt>Started</dt><dd>{formatDateTime(batch.started_at)}</dd>
            <dt>Completed</dt><dd>{formatDateTime(batch.completed_at)}</dd>
            <dt>Received by</dt><dd>{batch.created_by ?? batch.files[0]?.received_by ?? "—"}</dd>
            <dt>Operator</dt><dd>{batch.operator ?? "—"}</dd>
            <dt>Format</dt><dd>{batch.format_override ? `${batch.format_override.toUpperCase()} (override)` : "By extension"}</dd>
            <dt>Timezone</dt><dd>{batch.source_timezone ?? "—"}</dd>
            <dt>Date range</dt><dd>{batch.date_from || batch.date_to
              ? `${batch.date_from ?? "…"} to ${batch.date_to ?? "…"} (${batch.date_range_mode})` : "—"}</dd>
          </dl>
        </Card>
      </div>
    </>
  );
}
