import { ArrowRight, FileSpreadsheet, FileText, Trash2, UploadCloud, X } from "lucide-react";
import { useEffect, useRef, useState, type DragEvent } from "react";
import { useNavigate } from "react-router";

import { Card, ErrorNotice, ImportStepper, PageHeader } from "../../components/cdr-import/ui";
import { useAsync } from "../../hooks/cdr-import/useAsync";
import { getImportOptions } from "../../api/cdr-import/importsService";
import { fileKey, useAppState } from "../../state/cdr-import/AppState";
import { fileExtension, formatBytes, formatNumber } from "../../lib/cdr-import/format";
import { countCsvRows, isCountable } from "../../lib/cdr-import/rowCount";

interface Rejected { name: string; reason: string }

export function UploadPage() {
  const navigate = useNavigate();
  const { selectedCase, draftFiles, setDraftFiles, fileOperators, setFileOperator, settings } = useAppState();
  const { data: options, error: optionsError } = useAsync(getImportOptions, []);
  const [dragging, setDragging] = useState(false);
  const [rejected, setRejected] = useState<Rejected[]>([]);
  const inputRef = useRef<HTMLInputElement>(null);

  const allowed = options?.allowed_file_extensions ?? [];
  const maxBytes = (options?.max_upload_size_mb ?? 0) * 1024 * 1024;
  const maxFiles = options?.max_files_per_upload ?? 0;
  const totalBytes = draftFiles.reduce((sum, f) => sum + f.size, 0);
  // Row counts are read locally from delimited files only; nothing is sent to the server here.
  const [rowCounts, setRowCounts] = useState<Record<string, number | null>>({});
  useEffect(() => {
    let active = true;
    draftFiles.filter((f) => isCountable(f.name) && !(fileKey(f) in rowCounts)).forEach((f) => {
      void countCsvRows(f).then((n) => active && setRowCounts((c) => ({ ...c, [fileKey(f)]: n })));
    });
    return () => { active = false; };
  }, [draftFiles]); // eslint-disable-line react-hooks/exhaustive-deps
  const countedRows = draftFiles.reduce((sum, f) => sum + (rowCounts[fileKey(f)] ?? 0), 0);
  const allCounted = draftFiles.length > 0 && draftFiles.every((f) => rowCounts[fileKey(f)] != null);

  function addFiles(list: FileList | null) {
    if (!list || !options) return;
    const accepted: File[] = [];
    const problems: Rejected[] = [];
    const existing = new Set(draftFiles.map((f) => `${f.name}:${f.size}`));
    for (const file of Array.from(list)) {
      if (file.size === 0) problems.push({ name: file.name, reason: "File is empty" });
      else if (file.size > maxBytes) problems.push({ name: file.name, reason: `Larger than ${options.max_upload_size_mb} MB` });
      else if (existing.has(`${file.name}:${file.size}`)) problems.push({ name: file.name, reason: "Already selected" });
      else accepted.push(file);
    }
    const room = maxFiles - draftFiles.length;
    accepted.slice(room).forEach((f) => problems.push({ name: f.name, reason: `Limit of ${maxFiles} files per upload` }));
    setDraftFiles([...draftFiles, ...accepted.slice(0, Math.max(0, room))]);
    setRejected(problems);
  }

  function onDrop(event: DragEvent) {
    event.preventDefault();
    setDragging(false);
    addFiles(event.dataTransfer.files);
  }

  return (
    <>
      <PageHeader
        title="Upload files"
        description={<>Step 1 of 4 · {selectedCase ? <>Add the CDR files for case <strong>{selectedCase}</strong> (change the case with the selector in the header).</>
          : "Select a case in the header, then add the CDR files."} Originals are preserved unchanged and hashed (SHA-256) on receipt.</>}
        crumbs={[{ label: "Data Import" }, { label: "Upload" }]}
      />
      <ImportStepper current={0} />
      {optionsError && <ErrorNotice title="Could not load upload options." message={optionsError} />}

      <div className="stack">
          <Card title="Select files" hint={allowed.length ? `Accepted: ${allowed.map((e) => `.${e}`).join(", ")}` : undefined}>
            <div
              className={`dropzone${dragging ? " dragging" : ""}`}
              role="button"
              tabIndex={0}
              onClick={() => inputRef.current?.click()}
              onKeyDown={(e) => (e.key === "Enter" || e.key === " ") && inputRef.current?.click()}
              onDragOver={(e) => { e.preventDefault(); setDragging(true); }}
              onDragLeave={() => setDragging(false)}
              onDrop={onDrop}
            >
              <div className="dropzone-icon"><UploadCloud size={26} /></div>
              <h3>Drag &amp; drop CDR files here</h3>
              <p>or <span style={{ color: "var(--primary)", fontWeight: 600 }}>browse</span> to choose files ·
                up to {maxFiles || "…"} files, {options?.max_upload_size_mb ?? "…"} MB each</p>
              <input
                ref={inputRef}
                data-testid="file-input"
                type="file"
                multiple
                hidden
                accept={allowed.map((e) => `.${e}`).join(",")}
                onChange={(e) => { addFiles(e.target.files); e.target.value = ""; }}
              />
            </div>
            {rejected.length > 0 && (
              <div className="notice notice-danger" style={{ marginTop: 12 }}>
                <div style={{ flex: 1 }}>
                  <strong>{rejected.length} file(s) not added</strong>
                  <ul style={{ margin: "4px 0 0", paddingLeft: 18 }}>
                    {rejected.map((r) => <li key={r.name + r.reason}>{r.name}: {r.reason}</li>)}
                  </ul>
                </div>
                <button className="btn btn-ghost btn-sm" aria-label="Dismiss" onClick={() => setRejected([])}><X size={14} /></button>
              </div>
            )}
          </Card>

          <Card
            title={`Selected files (${draftFiles.length}${maxFiles ? ` of ${maxFiles}` : ""})`}
            hint={draftFiles.length ? `Total ${formatBytes(totalBytes)}${allCounted ? ` · ${formatNumber(countedRows)} records` : ""}` : undefined}
            actions={draftFiles.length > 0 && (
              <button className="btn btn-sm" onClick={() => setDraftFiles([])}><Trash2 size={14} />Clear all</button>
            )}
            flush
          >
            {draftFiles.length === 0 ? (
              <div className="empty">No files selected yet.</div>
            ) : (
              <div className="table-wrap">
                <datalist id="upload-operators">
                  {(options?.operators ?? []).map((o) => <option key={o} value={o} />)}
                </datalist>
                <table className="table">
                  <thead><tr><th>File</th><th>Type</th><th>Operator</th><th className="num">Size</th><th className="num">Records</th><th aria-label="Remove" /></tr></thead>
                  <tbody>
                    {draftFiles.map((file, index) => {
                      const ext = fileExtension(file.name);
                      const Icon = ext === "csv" || ext === "xml" ? FileText : FileSpreadsheet;
                      return (
                        <tr key={`${file.name}-${index}`}>
                          <td><div className="file-name"><span className="file-icon"><Icon size={16} /></span>{file.name}</div></td>
                          <td>{ext.toUpperCase() || "—"}
                            {!allowed.includes(ext) && (
                              <span className="pending-tag" title="Choose the format in the next step; the content is still checked">format override required</span>
                            )}
                          </td>
                          <td>
                            <input className="input input-sm" list="upload-operators" maxLength={100}
                                   aria-label={`Operator for ${file.name}`}
                                   placeholder={settings.operator || "Import operator"}
                                   value={fileOperators[fileKey(file)] ?? ""}
                                   onChange={(e) => setFileOperator(fileKey(file), e.target.value)} />
                          </td>
                          <td className="num">{formatBytes(file.size)}</td>
                          <td className="num cell-muted" title="Counted in your browser; the exact figure is confirmed after import">
                            {isCountable(file.name)
                              ? (rowCounts[fileKey(file)] != null ? formatNumber(rowCounts[fileKey(file)] as number) : "counting…")
                              : "after import"}
                          </td>
                          <td className="num">
                            <button className="btn btn-ghost btn-sm" aria-label={`Remove ${file.name}`}
                                    onClick={() => setDraftFiles(draftFiles.filter((_, i) => i !== index))}>
                              <X size={15} />
                            </button>
                          </td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              </div>
            )}
          </Card>
      </div>

      <div className="action-bar">
        <span className="action-why" role="note">
          {draftFiles.length === 0 ? "Choose at least one file to continue." : !selectedCase ? "Select a case in the header to continue." : ""}
        </span>
        <div className="actions end">
          <button className="btn btn-primary" disabled={draftFiles.length === 0 || !selectedCase}
                  onClick={() => navigate("/import/settings")}>
            Continue to settings <ArrowRight size={16} />
          </button>
        </div>
      </div>
    </>
  );
}
