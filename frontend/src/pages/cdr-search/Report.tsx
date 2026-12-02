import { useState, type ChangeEvent, type FormEvent } from 'react'
import { Download } from 'lucide-react'
import { api, errorMessage } from '../../api/cdr-search/client'
import { Card, DateRange, Disclaimer, Field, PageHeader } from '../../components/cdr-search/Common'
import { NeedCase } from '../../components/cdr-search/DataState'
import { NumberInput, useActiveNumbers } from '../../components/cdr-search/NumberPicker'
import { lastYear } from './Anomalies'
import { useCase } from '../../state/cdr-search/CaseContext'

/** Save a Blob under a file name (browser download). Kept separate so tests can replace it. */
export function saveBlob(blob: Blob, name: string): void {
  const url = URL.createObjectURL(blob)
  const a = document.createElement('a')
  a.href = url
  a.download = name
  a.click()
  URL.revokeObjectURL(url)
}

interface ReportForm {
  number: string
  format: string
  start_date: string
  end_date: string
}

interface ReportDone {
  filename: string
  sha256: string | null
  size: number
}

export default function Report() {
  const { caseId } = useCase()
  const [form, setForm] = useState<ReportForm>(() => ({ number: '', format: 'pdf', ...lastYear() }))
  const active = useActiveNumbers(caseId)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [done, setDone] = useState<ReportDone | null>(null)
  const set = (k: keyof ReportForm) => (e: ChangeEvent<HTMLInputElement | HTMLSelectElement>) => setForm({ ...form, [k]: e.target.value })

  if (!caseId) return <><PageHeader title="Analysis Report" /><NeedCase /></>

  const generate = async (e: FormEvent) => {
    e.preventDefault()
    setBusy(true); setError(null); setDone(null)
    try {
      const { blob, sha256, filename } = await api.report({ case_id: caseId, number: form.number.trim(), format: form.format,
        start_date: form.start_date, end_date: form.end_date })
      saveBlob(blob, filename)
      setDone({ filename, sha256, size: blob.size })
    } catch (err) {
      setError(errorMessage(err) || 'The report could not be created.')
    } finally { setBusy(false) }
  }

  return (
    <div className="stack">
      <PageHeader title="Analysis Report"
        description="Download the communication analysis of the case, or of one number." />
      <Card>
        <form className="filters" onSubmit={generate}>
          <Field label="Number" hint="Empty = whole case"><NumberInput value={form.number} onChange={set('number')} suggestions={active} aria-label="Number" /></Field>
          <Field label="Format">
            <select value={form.format} onChange={set('format')} aria-label="Format">
              <option value="pdf">PDF – to read or print</option><option value="xlsx">Excel – to analyse</option>
            </select>
          </Field>
          <DateRange value={form} onChange={setForm} />
          <div className="row"><button className="btn btn-primary" type="submit" disabled={busy}><Download size={14} aria-hidden="true" /> {busy ? 'Creating…' : 'Create and download'}</button></div>
        </form>
      </Card>
      {error && <p className="error-inline" role="alert">{error}</p>}
      {done && (
        <Card title="Report created">
          <dl className="kv" data-section="report-done">
            <div><dt>File</dt><dd>{done.filename} ({done.size} bytes)</dd></div>
            <div><dt>SHA-256</dt><dd className="mono small">{done.sha256 || 'not provided'}</dd></div>
          </dl>
          <p className="muted small">The same SHA-256 is recorded in the audit trail of the case (action report.export), so a copy of this file can be verified later.</p>
        </Card>
      )}
      <Disclaimer>NOT CERTIFIED: this is a development report, not an official or certified forensic report (no approval or signature process exists). Its results are indicators for analyst review, not conclusions.</Disclaimer>
      <p className="muted small" data-section="report-contents">The report covers frequency and duration, contacts, links with persons of interest, devices, anomaly indicators, analyst labels and the audit trail.</p>
    </div>
  )
}
