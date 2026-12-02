import { useMemo, useState, type ChangeEvent } from 'react'
import { Background, Controls, Handle, Position, ReactFlow, type Edge, type Node, type NodeProps } from '@xyflow/react'
import { AlertTriangle, Check, Fingerprint, Phone, RefreshCw, Smartphone } from 'lucide-react'
import { api } from '../../api/cdr-search/client'
import { Card, DateRange, Disclaimer, EvidenceButton, Field, KpiCard, PageHeader } from '../../components/cdr-search/Common'
import { DataState, NeedCase } from '../../components/cdr-search/DataState'
import { NumberInput, useActiveNumbers } from '../../components/cdr-search/NumberPicker'
import { useCase } from '../../state/cdr-search/CaseContext'
import { useApi } from '../../hooks/cdr-search/useApi'
import { fmtDateTime } from '../../lib/cdr-search/format'
import type { AssociationItem, DeviceAssociationsResponse, DeviceGraphEdge, DeviceGraphNode } from '../../types/cdr-search/types'

type DevNodeData = { id: string; label: string; type: string; flag: boolean }
type DevFlowNode = Node<DevNodeData, 'dev'>

function DevNode({ data }: NodeProps<DevFlowNode>) {
  return (
    <div className={`graph-node ${data.type === 'imei' ? 'imei' : ''} ${data.flag ? 'focus' : ''}`}>
      <Handle type="target" position={Position.Left} style={{ opacity: 0 }} />
      <div className="mono">{data.label}</div><div className="sub">{data.type.toUpperCase()}</div>
      <Handle type="source" position={Position.Right} style={{ opacity: 0 }} />
    </div>
  )
}
const nodeTypes = { dev: DevNode }

interface Observation {
  first_observed?: string | null
  last_observed?: string | null
}

/** First and last observation over a list of {first_observed, last_observed}. */
export function span(items: Observation[]): { first: string | null; last: string | null } {
  const firsts = items.map((i) => i.first_observed).filter((v): v is string => Boolean(v)).sort()
  const lasts = items.map((i) => i.last_observed).filter((v): v is string => Boolean(v)).sort()
  return { first: firsts[0] || null, last: lasts[lasts.length - 1] || null }
}

/** The part of the number <-> IMEI graph that is worth drawing: the flagged numbers and IMEIs and whatever they are linked to. */
export function flaggedGraph(
  graph: { nodes: DeviceGraphNode[]; edges: DeviceGraphEdge[] },
  multiNumbers: Set<string>,
  sharedImeis: Set<string>,
): { nodes: DeviceGraphNode[]; edges: DeviceGraphEdge[]; flagged: Set<string> } {
  const flagged = new Set(graph.nodes.filter((n) => (n.type === 'number' ? multiNumbers : sharedImeis).has(n.label)).map((n) => n.id))
  const edges = graph.edges.filter((e) => flagged.has(e.source) || flagged.has(e.target))
  const keep = new Set(edges.flatMap((e) => [e.source, e.target]))
  return { nodes: graph.nodes.filter((n) => keep.has(n.id)), edges, flagged }
}

function Range({ items }: { items: Observation[] }) {
  const s = span(items)
  return s.first ? <>{fmtDateTime(s.first)} – {fmtDateTime(s.last)}</> : <>–</>
}

function ValueList({ items }: { items: AssociationItem[] }) {
  if (!items.length) return <span className="muted">–</span>
  return (
    <ul className="plain-list">{items.map((i) => (
      <li key={i.value}><span className="mono">{i.value}</span> <span className="muted small">({i.record_count})</span></li>
    ))}</ul>
  )
}

const unique = (lists: string[][]): string[] => [...new Set(lists.flat().filter(Boolean))]

interface DeviceForm {
  number: string
  imei: string
  start_date: string
  end_date: string
}

export default function DeviceAssociations() {
  const { caseId } = useCase()
  const active = useActiveNumbers(caseId)
  const [form, setForm] = useState<DeviceForm>({ number: '', imei: '', start_date: '', end_date: '' })
  const [applied, setApplied] = useState<DeviceForm>(form)
  const [onlyMulti, setOnlyMulti] = useState(false)
  const [view, setView] = useState('number')
  const q = useApi<DeviceAssociationsResponse>(() => api.deviceAssociations({ case_id: caseId, ...applied }), [caseId, JSON.stringify(applied)], { enabled: Boolean(caseId) })
  const set = (k: keyof DeviceForm) => (e: ChangeEvent<HTMLInputElement>) => setForm({ ...form, [k]: e.target.value })

  const flow = useMemo<{ nodes: DevFlowNode[]; edges: Edge[]; rows: number }>(() => {
    if (!q.data) return { nodes: [], edges: [], rows: 0 }
    const multiNums = new Set(q.data.numbers_with_multiple_imeis)
    const sharedImeis = new Set(q.data.shared_imeis.map((i) => i.imei))
    const g = flaggedGraph(q.data.graph, multiNums, sharedImeis)
    const nums = g.nodes.filter((n) => n.type === 'number')
    const imeis = g.nodes.filter((n) => n.type === 'imei')
    const nodes: DevFlowNode[] = [
      ...nums.map((n, i) => ({ id: n.id, type: 'dev' as const, position: { x: 0, y: i * 70 }, data: { ...n, flag: multiNums.has(n.label) } })),
      ...imeis.map((n, i) => ({ id: n.id, type: 'dev' as const, position: { x: 380, y: i * 70 }, data: { ...n, flag: sharedImeis.has(n.label) } })),
    ]
    const edges: Edge[] = g.edges.map((e) => ({
      id: e.id, source: e.source, target: e.target, label: String(e.record_count),
      style: { stroke: 'var(--text-muted)' }, labelStyle: { fill: 'var(--text-primary)', fontSize: 11 },
      labelBgStyle: { fill: 'var(--surface-1)' },
    }))
    return { nodes, edges, rows: Math.max(nums.length, imeis.length) }
  }, [q.data])

  if (!caseId) return <><PageHeader title="Devices & SIMs" /><NeedCase /></>
  return (
    <div className="stack">
      <PageHeader title="Devices & SIMs" description="Which handsets and SIMs each number was observed with, and the reverse." />
      <Card>
        <form className="filters" onSubmit={(e) => { e.preventDefault(); setApplied(form) }}>
          <Field label="Number"><NumberInput value={form.number} onChange={set('number')} suggestions={active} /></Field>
          <Field label="IMEI"><input value={form.imei} onChange={set('imei')} /></Field>
          <DateRange value={form} onChange={setForm} />
          <div className="row"><button className="btn btn-primary" type="submit"><RefreshCw size={14} aria-hidden="true" /> Analyse</button></div>
        </form>
      </Card>
      <DataState {...q} onRetry={q.reload} isEmpty={(d) => !d.number_to_imeis.length} emptyTitle="No device observations">
        {(d) => {
          const numRows = onlyMulti ? d.number_to_imeis.filter((n) => n.multiple_imeis) : d.number_to_imeis
          const imeiRows = onlyMulti ? d.imei_to_numbers.filter((i) => i.multiple_numbers) : d.imei_to_numbers
          const sims = new Set(d.number_to_imeis.flatMap((n) => n.imsis.map((i) => i.value)))
          const multiNumbers = d.number_to_imeis.filter((n) => n.multiple_imeis)
          const nMulti = d.numbers_with_multiple_imeis.length
          const nShared = d.shared_imeis.length
          const noImei = d.number_to_imeis.reduce((a, n) => a + (n.records_without_imei || 0), 0)
          return (
            <>
              <div className="grid grid-kpi">
                <KpiCard icon={Phone} label="Numbers with IMEI data" value={d.number_to_imeis.length} />
                <KpiCard icon={Smartphone} label="Distinct IMEIs" value={d.imei_to_numbers.length} />
                <KpiCard icon={Fingerprint} label="Distinct SIMs (IMSI)" value={sims.size} />
                <KpiCard icon={nMulti ? AlertTriangle : Check} label="Numbers with >1 IMEI" value={nMulti} hint="one number, several handsets" />
                <KpiCard icon={nShared ? AlertTriangle : Check} label="IMEIs with >1 number" value={nShared} hint="one handset, several numbers" />
              </div>
              {(multiNumbers.length > 0 || nShared > 0) && (
                <Card title="Worth a look">
                  <ul className="finding-list">
                    {multiNumbers.map((n) => (
                      <li key={`n-${n.number}`}><strong className="mono">{n.number}</strong> was used with <strong>{n.imei_count} IMEIs</strong>
                        {n.changes > 0 ? ` (${n.changes} change(s) of handset)` : ''}.</li>
                    ))}
                    {d.shared_imeis.map((i) => (
                      <li key={`i-${i.imei}`}>IMEI <strong className="mono">{i.imei}</strong> was used with <strong>{i.number_count} numbers</strong>.</li>
                    ))}
                  </ul>
                </Card>
              )}
              <details className="how-to-read">
                <summary>How to read this</summary>
                <Disclaimer>{d.notes.join(' ')}</Disclaimer>
                <p className="muted small">These are observations from the records, not a conclusion about the people involved.</p>
              </details>
              {flow.nodes.length > 0 ? (flow.nodes.length <= 300 && (
                <Card title="Number ↔ IMEI relationships">
                  <div className="graph-wrap" style={{ height: Math.min(560, Math.max(280, flow.rows * 70 + 60)) }}>
                    <ReactFlow nodes={flow.nodes} edges={flow.edges} nodeTypes={nodeTypes} fitView nodesConnectable={false}
                               proOptions={{ hideAttribution: true }}>
                      <Background color="var(--grid)" /><Controls showInteractive={false} />
                    </ReactFlow>
                  </div>
                  <p className="muted small">Only the numbers and IMEIs with more than one association, and what they are linked to. Edge label: supporting records.</p>
                </Card>
              )) : (
                <p className="muted">Every number was seen with one handset and every handset with one number, so there is no relationship to draw.</p>
              )}
              <Card title="Devices and SIMs" actions={(
                <div className="row">
                  <label className="inline"><input type="checkbox" checked={onlyMulti} onChange={(e) => setOnlyMulti(e.target.checked)} /> Only multiple associations</label>
                  <div className="seg" role="group" aria-label="List by">
                    {[['number', 'By number'], ['imei', 'By IMEI']].map(([id, text]) => (
                      <button key={id} type="button" className="btn btn-sm" aria-pressed={view === id} onClick={() => setView(id)}>{text}</button>
                    ))}
                  </div>
                </div>
              )}>
                <div className="table-wrap">
                  {view === 'number' ? (
                    <table className="table">
                      <thead><tr><th scope="col">Number</th><th scope="col">IMEI (records)</th><th scope="col">IMSI (records)</th>
                        <th scope="col">First – last seen</th><th scope="col">Evidence</th></tr></thead>
                      <tbody>{numRows.map((n) => {
                        const ids = unique([...n.imeis, ...n.imsis].map((i) => i.supporting_record_ids || []))
                        return (
                          <tr key={n.number}>
                            <td className="mono">{n.number}{n.multiple_imeis && <span className="flag">Multiple IMEIs</span>}</td>
                            <td style={{ whiteSpace: 'normal' }}>
                              <ValueList items={n.imeis} />
                              {n.changes > 0 && (
                                <details className="timeline">
                                  <summary>{n.changes} change(s) of handset</summary>
                                  <ol className="notes">{n.timeline.map((s) => (
                                    <li key={`${s.imei}-${s.first_record_id}`}><span className="mono">{s.imei}</span> {fmtDateTime(s.from)} → {fmtDateTime(s.to)} ({s.record_count})</li>
                                  ))}</ol>
                                </details>
                              )}
                            </td>
                            <td style={{ whiteSpace: 'normal' }}><ValueList items={n.imsis} /></td>
                            <td><Range items={[...n.imeis, ...n.imsis]} /></td>
                            <td><EvidenceButton recordIds={ids} count={ids.length} title={`${n.number} – devices`} label="records" /></td>
                          </tr>
                        )
                      })}</tbody>
                    </table>
                  ) : (
                    <table className="table">
                      <thead><tr><th scope="col">IMEI</th><th scope="col">Numbers (records)</th><th scope="col">First – last seen</th><th scope="col">Evidence</th></tr></thead>
                      <tbody>{imeiRows.map((i) => {
                        const ids = unique(i.numbers.map((x) => x.supporting_record_ids || []))
                        return (
                          <tr key={i.imei}>
                            <td className="mono">{i.imei}{i.multiple_numbers && <span className="flag">Multiple numbers</span>}</td>
                            <td style={{ whiteSpace: 'normal' }}><ValueList items={i.numbers} /></td>
                            <td><Range items={i.numbers} /></td>
                            <td><EvidenceButton recordIds={ids} count={ids.length} title={`${i.imei} – numbers`} label="records" /></td>
                          </tr>
                        )
                      })}</tbody>
                    </table>
                  )}
                  {(view === 'number' ? numRows : imeiRows).length === 0 && <p className="muted">No multiple associations in this selection.</p>}
                </div>
                {noImei > 0 && <p className="muted small">{noImei} record(s) of these numbers carry no IMEI and are not listed.</p>}
              </Card>
            </>
          )
        }}
      </DataState>
    </div>
  )
}
