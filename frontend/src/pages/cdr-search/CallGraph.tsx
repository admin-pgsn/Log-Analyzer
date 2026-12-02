import { useEffect, useMemo, useState, type ChangeEvent } from 'react'
import {
  Background, Controls, Handle, MarkerType, Position, ReactFlow, type Edge, type Node, type NodeProps,
} from '@xyflow/react'
import { Download, Expand, Pin, PinOff, RefreshCw, Target } from 'lucide-react'
import { api, errorMessage } from '../../api/cdr-search/client'
import { Card, DateRange, Disclaimer, EvidenceButton, Field, PageHeader } from '../../components/cdr-search/Common'
import { AssociationsPanel } from '../../components/cdr-search/Associations'
import { DataState, NeedCase } from '../../components/cdr-search/DataState'
import { componentLayout } from '../../components/cdr-search/graphLayout'
import { NumberInput, useActiveNumbersState } from '../../components/cdr-search/NumberPicker'
import { useCase } from '../../state/cdr-search/CaseContext'
import { useEvidence } from '../../state/cdr-search/EvidenceContext'
import { useApi } from '../../hooks/cdr-search/useApi'
import { fmtDateTime, fmtDuration } from '../../lib/cdr-search/format'
import { LABELS, labelOf } from '../../lib/cdr-search/labels'
import type {
  DeviceAssociationsResponse, GraphEdge, GraphNode, GraphResponse, LabelEvent, LabelOverride,
} from '../../types/cdr-search/types'

const DEVICE_CAP = 200  // device nodes drawn at most (a very large case stays readable)
const WHOLE_CASE_MAX = 30  // numbers drawn when the whole case is shown (the busiest ones; the rest on request)

export { LABELS, labelOf }

type LabelOverrides = Record<string, LabelOverride | null>

/** Overlay labels the analyst has just set or cleared (value null = cleared) on the nodes the API returned. */
export function applyLabels(graph: GraphResponse, overrides?: LabelOverrides): GraphResponse
export function applyLabels(graph: GraphResponse | null, overrides?: LabelOverrides): GraphResponse | null
export function applyLabels(graph: GraphResponse | null, overrides?: LabelOverrides): GraphResponse | null {
  if (!graph || !overrides || !Object.keys(overrides).length) return graph
  return {
    ...graph,
    nodes: graph.nodes.map((n) => {
      if (!(n.id in overrides)) return n
      const o = overrides[n.id]
      return { ...n, analyst_label: o ? (o.label as GraphNode['analyst_label']) : null, analyst_label_note: o ? o.note ?? null : null,
        analyst_label_set_by: o ? o.set_by ?? null : null, analyst_label_set_at: o ? o.set_at ?? null : null }
    }),
  }
}

/** A device (IMEI / IMSI) drawn next to the number it was recorded with. */
export type DeviceLinkNode = {
  id: string
  kind: 'imei' | 'imsi'
  value: string
}

export interface DeviceLinkEdge {
  id: string
  source: string
  target: string
  record_count: number
  record_ids: string[]
}

export interface DeviceLinks {
  nodes: DeviceLinkNode[]
  edges: DeviceLinkEdge[]
}

type NumberNodeData = { node: GraphNode; pinned: boolean; dim: boolean }
type DeviceNodeData = DeviceLinkNode & { dim: boolean }
type NumberFlowNode = Node<NumberNodeData, 'number'>
type DeviceFlowNode = Node<DeviceNodeData, 'device'>
export type CallGraphFlowNode = NumberFlowNode | DeviceFlowNode

function NumberNode({ data }: NodeProps<NumberFlowNode>) {
  const n = data.node
  const lab = labelOf(n.analyst_label)
  const cls = ['graph-node', n.is_focus && 'focus', n.observed_role === 'counterparty_only' && !lab && 'counterparty',
    n.identity_status === 'verified' && 'verified', lab && lab.cls, data.pinned && 'pinned', data.dim && 'dim'].filter(Boolean).join(' ')
  return (
    <div className={cls} title={`${n.id} – ${lab ? `${lab.text} (analyst label), ` : ''}${n.observed_role.replace('_', ' ')}, ${n.identity_status}`}>
      <Handle type="target" position={Position.Top} style={{ opacity: 0 }} />
      {n.is_focus && <div className="node-tag">TARGET</div>}
      <div className="mono">{n.label}</div>
      <div className="sub">{lab ? lab.text : n.observed_role === 'served_subscriber' ? 'subscriber in data' : 'unknown contact'}
        {n.identity_status === 'verified' ? ' · verified' : ''}{data.pinned ? ' · pinned' : ''}</div>
      <Handle type="source" position={Position.Bottom} style={{ opacity: 0 }} />
    </div>
  )
}

function DeviceNode({ data }: NodeProps<DeviceFlowNode>) {
  return (
    <div className={`graph-node ${data.kind} ${data.dim ? 'dim' : ''}`} title={`${data.kind.toUpperCase()} ${data.value}`}>
      <Handle type="target" position={Position.Top} style={{ opacity: 0 }} />
      <div className="mono">{data.value}</div><div className="sub">{data.kind.toUpperCase()}</div>
      <Handle type="source" position={Position.Bottom} style={{ opacity: 0 }} />
    </div>
  )
}
const nodeTypes = { number: NumberNode, device: DeviceNode }

/** Merge graphs from several requests by node / edge id (nothing is added that the API did not return). */
export function mergeGraphs(base: GraphResponse, extras: GraphResponse[]): GraphResponse
export function mergeGraphs(base: GraphResponse | null, extras: GraphResponse[]): GraphResponse | null
export function mergeGraphs(base: GraphResponse | null, extras: GraphResponse[]): GraphResponse | null {
  if (!base) return base
  const nodes = new Map(base.nodes.map((n) => [n.id, n]))
  const edges = new Map(base.edges.map((e) => [e.id, e]))
  extras.forEach((g) => {
    g.nodes.forEach((n) => { if (!nodes.has(n.id)) nodes.set(n.id, { ...n, is_focus: false }) })
    g.edges.forEach((e) => { if (!edges.has(e.id)) edges.set(e.id, e) })
  })
  return { ...base, nodes: [...nodes.values()], edges: [...edges.values()] }
}

/** Direct = a link of the target; indirect = a link between two other numbers. Without a target every link is shown. */
export function filterScope(graph: GraphResponse, scope: string): GraphResponse {
  const focus = graph.focus_number
  if (!focus || scope === 'all') return graph
  const edges = graph.edges.filter((e) => (scope === 'direct' ? e.source === focus || e.target === focus : e.source !== focus && e.target !== focus))
  const keep = new Set([focus])
  edges.forEach((e) => { keep.add(e.source); keep.add(e.target) })
  return { ...graph, edges, nodes: graph.nodes.filter((n) => keep.has(n.id)) }
}

/** Keep the `max` busiest numbers (by records) and the links between them; `hidden` says how many were left out. */
export function limitNodes(graph: GraphResponse, max: number): { graph: GraphResponse; hidden: number } {
  if (graph.nodes.length <= max) return { graph, hidden: 0 }
  const keep = new Set([...graph.nodes].sort((a, b) => (b.record_count || 0) - (a.record_count || 0) || a.id.localeCompare(b.id)).slice(0, max).map((n) => n.id))
  return {
    graph: { ...graph, nodes: graph.nodes.filter((n) => keep.has(n.id)), edges: graph.edges.filter((e) => keep.has(e.source) && keep.has(e.target)) },
    hidden: graph.nodes.length - max,
  }
}

/** IMEI / IMSI relationship nodes from the device-association result, for the numbers that are in the graph. */
export function deviceLinks(assoc: DeviceAssociationsResponse | null | undefined, numberIds: Set<string>): DeviceLinks {
  const nodes: DeviceLinkNode[] = []
  const edges: DeviceLinkEdge[] = []
  if (!assoc) return { nodes, edges }
  for (const n of assoc.number_to_imeis || []) {
    if (!numberIds.has(n.number)) continue
    const lists: Array<['imei' | 'imsi', typeof n.imeis]> = [['imei', n.imeis || []], ['imsi', n.imsis || []]]
    for (const [kind, list] of lists) {
      for (const d of list) {
        if (nodes.length >= DEVICE_CAP) return { nodes, edges }
        const id = `${kind}:${d.value}`
        if (!nodes.some((x) => x.id === id)) nodes.push({ id, kind, value: d.value })
        edges.push({ id: `dev:${n.number}:${id}`, source: n.number, target: id, record_count: d.record_count, record_ids: d.supporting_record_ids })
      }
    }
  }
  return { nodes, edges }
}

export interface FlowOptions {
  pinned?: Set<string>
  devices?: DeviceLinks
}

/** What a clicked edge hands to the evidence drawer (a number-to-number link, or a device association). */
type EdgeData = Partial<GraphEdge> & { source: string; target: string; record_count: number; record_ids: string[]; device?: boolean }

export function toFlow(graph: GraphResponse, selectedId: string | null, options: FlowOptions = {}): { nodes: CallGraphFlowNode[]; edges: Edge[] } {
  const { pinned = new Set<string>(), devices = { nodes: [], edges: [] } } = options
  const pos = componentLayout(graph.nodes, graph.edges, graph.focus_number)
  const neighbours = new Set<string>()
  if (selectedId) {
    neighbours.add(selectedId)
    graph.edges.forEach((e) => {
      if (e.source === selectedId) neighbours.add(e.target)
      if (e.target === selectedId) neighbours.add(e.source)
    })
    devices.edges.forEach((e) => { if (e.source === selectedId) neighbours.add(e.target) })
  }
  const max = Math.max(1, ...graph.edges.map((e) => e.record_count))
  const nodes: CallGraphFlowNode[] = graph.nodes.map((n) => ({
    id: n.id, type: 'number' as const, position: pos.get(n.id) || { x: 0, y: 0 },
    data: { node: n, pinned: pinned.has(n.id), dim: Boolean(selectedId && !neighbours.has(n.id) && !pinned.has(n.id)) },
  }))
  // Device nodes sit just outside their number, away from the centre.
  const perOwner = new Map<string | undefined, number>()
  devices.nodes.forEach((d) => {
    const owner = devices.edges.find((e) => e.target === d.id)?.source
    const o = (owner !== undefined && pos.get(owner)) || { x: 0, y: 0 }
    const k = perOwner.get(owner) || 0
    perOwner.set(owner, k + 1)
    const len = Math.hypot(o.x, o.y) || 1
    const ux = o.x / len || 0
    const uy = o.y / len || 1
    nodes.push({
      id: d.id, type: 'device' as const, draggable: true,
      position: { x: Math.round(o.x + ux * 130 + (k % 3 - 1) * 150), y: Math.round(o.y + uy * 120 + Math.floor(k / 3) * 70) },
      data: { ...d, dim: Boolean(selectedId && !neighbours.has(d.id)) },
    })
  })
  const edges: Edge[] = graph.edges.map((e) => {
    const touches = !selectedId || e.source === selectedId || e.target === selectedId
    return {
      id: e.id, source: e.source, target: e.target,
      label: String(e.record_count),
      markerEnd: e.direction_known ? { type: MarkerType.ArrowClosed, width: 16, height: 16 } : undefined,
      style: {
        strokeWidth: 1 + (4 * e.record_count) / max,
        strokeDasharray: e.direction_known ? undefined : '5 4',
        opacity: touches ? 1 : 0.15,
        stroke: 'var(--text-muted)',
      },
      labelStyle: { fill: 'var(--text-primary)', fontSize: 11 },
      labelBgStyle: { fill: 'var(--surface-1)' },
      data: e,
    }
  })
  devices.edges.forEach((e) => {
    edges.push({
      id: e.id, source: e.source, target: e.target, label: String(e.record_count),
      style: { stroke: 'var(--series-3)', strokeDasharray: '2 3', opacity: !selectedId || e.source === selectedId ? 1 : 0.15 },
      labelStyle: { fill: 'var(--text-primary)', fontSize: 11 }, labelBgStyle: { fill: 'var(--surface-1)' },
      data: { ...e, device: true },
    })
  })
  return { nodes, edges }
}

// ----------------------------------------------------------------- export (client-side, from the data on screen)
const safe = (v: unknown): string => {
  const s = String(v ?? '')
  return /^[=+\-@\t\r]/.test(s) ? `'${s}` : s
}
const csvCell = (v: unknown): string => `"${safe(v).replace(/"/g, '""')}"`

export function graphCsv(graph: GraphResponse, devices: DeviceLinks): string {
  const rows: unknown[][] = [['source', 'target', 'kind', 'records', 'calls', 'sms', 'total_duration_seconds', 'first_observed', 'last_observed']]
  graph.edges.forEach((e) => rows.push([e.source, e.target, e.direction_known ? 'directed' : 'direction not recorded', e.record_count, e.call_count,
    e.sms_count, e.total_duration_seconds, e.first_observed, e.last_observed]))
  devices.edges.forEach((e) => rows.push([e.source, e.target, 'device association', e.record_count, '', '', '', '', '']))
  return rows.map((r) => r.map(csvCell).join(',')).join('\n')
}

function download(name: string, text: string, type: string): void {
  const url = URL.createObjectURL(new Blob([text], { type }))
  const a = document.createElement('a')
  a.href = url; a.download = name; a.click()
  URL.revokeObjectURL(url)
}

/** Mark the selected number as suspect / associate / person of interest, or clear the label. Saved on the server
 * as an append-only event and audited; the graph keeps the observed role next to the label. */
export function LabelEditor({ caseId, node, onChanged }: { caseId: string; node: GraphNode; onChanged: (value: LabelOverride | null) => void }) {
  const [note, setNote] = useState(node.analyst_label_note || '')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [history, setHistory] = useState<LabelEvent[] | null>(null)
  const current = labelOf(node.analyst_label)
  const save = async (label: string | null) => {
    setBusy(true); setError(null); setHistory(null)
    try {
      const done = label
        ? await api.setLabel({ case_id: caseId }, { number: node.id, label, note: note.trim() || null })
        : await api.clearLabel({ case_id: caseId, number: node.id })
      onChanged(label ? { label: done.label, note: done.note, set_by: done.set_by, set_at: done.set_at } : null)
      if (!label) setNote('')
    } catch (err) {
      setError(errorMessage(err) || 'The label could not be saved.')
    } finally { setBusy(false) }
  }
  const showHistory = async () => {
    setError(null)
    try { setHistory((await api.labelHistory({ case_id: caseId, number: node.id })).events) } catch (err) { setError(errorMessage(err) || 'The history could not be loaded.') }
  }
  return (
    <section aria-label="Analyst label">
      <h4>Analyst label</h4>
      <p className="muted small">{current ? <>Marked <b>{current.text.toLowerCase()}</b>{node.analyst_label_set_by ? ` by ${node.analyst_label_set_by}` : ''}{node.analyst_label_set_at ? ` on ${fmtDateTime(node.analyst_label_set_at)}` : ''}.</>
        : 'No label: shown as recorded in the data. A label is your own designation, not proof.'}</p>
      <Field label="Note (optional)"><textarea rows={2} maxLength={500} value={note} onChange={(e) => setNote(e.target.value)} /></Field>
      <div className="row node-actions">
        {LABELS.map((l) => (
          <button key={l.id} className="btn btn-sm" disabled={busy} aria-pressed={node.analyst_label === l.id} onClick={() => save(l.id)}>Mark as {l.text.toLowerCase()}</button>
        ))}
        <button className="btn btn-sm" disabled={busy || !current} onClick={() => save(null)}>Clear label</button>
        <button className="btn btn-sm btn-link" onClick={showHistory}>Label history</button>
      </div>
      {error && <p className="error-inline" role="alert">{error}</p>}
      {history && (history.length === 0 ? <p className="muted small">No label changes yet.</p> : (
        <ul className="notes">{history.map((e) => (
          <li key={e.event_id}>{fmtDateTime(e.set_at)} · {e.set_by}: {e.label ? labelOf(e.label)?.text : 'label cleared'}{e.note ? ` – ${e.note}` : ''}</li>
        ))}</ul>
      ))}
    </section>
  )
}

interface GraphForm {
  number: string
  entity_type: string
  depth: string
  comm_category: string
  min_records: string
  start_date: string
  end_date: string
}

export default function CallGraph() {
  const { caseId } = useCase()
  const openRecords = useEvidence()
  const [form, setForm] = useState<GraphForm>({ number: '', entity_type: 'number', depth: '1', comm_category: '', min_records: '1', start_date: '', end_date: '' })
  const [assocDepth, setAssocDepth] = useState('2')
  const [showAll, setShowAll] = useState(false)
  const [moreOpen, setMoreOpen] = useState(false)
  const [ready, setReady] = useState(false)  // false until the first target is chosen (the case's most active number)
  const { items: active, loaded: activeLoaded } = useActiveNumbersState(caseId)
  const [showDevices, setShowDevices] = useState(false)
  const [applied, setApplied] = useState<GraphForm>(form)
  const [scope, setScope] = useState('all')
  const [selected, setSelected] = useState<string | null>(null)
  const [pinned, setPinned] = useState<Set<string>>(() => new Set())
  const [expanded, setExpanded] = useState<GraphResponse[]>([])
  const [expandError, setExpandError] = useState<string | null>(null)
  const [labelOv, setLabelOv] = useState<LabelOverrides>({})  // `${caseId}|${number}` -> label just saved (null = cleared)
  const byNumber = applied.entity_type === 'number'  // IMEI / IMSI targets are answered by the associations section only
  const { entity_type: _t, ...graphParams } = applied
  const q = useApi<GraphResponse>(() => api.graph({ case_id: caseId, ...graphParams }), [caseId, JSON.stringify(graphParams)], { enabled: Boolean(caseId) && byNumber && ready })
  const dev = useApi<DeviceAssociationsResponse>(() => api.deviceAssociations({ case_id: caseId, number: applied.number, start_date: applied.start_date, end_date: applied.end_date }),
    [caseId, JSON.stringify(applied)], { enabled: Boolean(caseId) && showDevices })
  const set = (k: keyof GraphForm) => (e: ChangeEvent<HTMLInputElement | HTMLSelectElement>) => setForm({ ...form, [k]: e.target.value })

  // Open on the case's most active number (one hop) instead of drawing every number of the case at once.
  useEffect(() => {
    if (!caseId || !activeLoaded || ready) return
    setReady(true)
    if (applied.number || !active.length) return
    const next = { ...form, number: active[0].number, depth: '1' }
    setForm(next); setApplied(next)
  }, [caseId, activeLoaded, ready]) // eslint-disable-line react-hooks/exhaustive-deps

  const merged = useMemo(() => (q.data ? mergeGraphs(q.data, expanded) : null), [q.data, expanded])
  const caseOv = useMemo<LabelOverrides>(() => Object.fromEntries(Object.entries(labelOv).filter(([k]) => k.startsWith(`${caseId}|`)).map(([k, v]) => [k.slice(caseId.length + 1), v])), [labelOv, caseId])
  const labelled = useMemo(() => applyLabels(merged, caseOv), [merged, caseOv])
  const scoped = useMemo(() => (labelled ? filterScope(labelled, scope) : null), [labelled, scope])
  const { shown, hidden } = useMemo<{ shown: GraphResponse | null; hidden: number }>(() => {
    if (!scoped) return { shown: null, hidden: 0 }
    if (scoped.focus_number || showAll) return { shown: scoped, hidden: 0 }
    const l = limitNodes(scoped, WHOLE_CASE_MAX)
    return { shown: l.graph, hidden: l.hidden }
  }, [scoped, showAll])
  const devices = useMemo<DeviceLinks>(() => (showDevices && shown ? deviceLinks(dev.data, new Set(shown.nodes.map((n) => n.id))) : { nodes: [], edges: [] }),
    [showDevices, dev.data, shown])
  const flow = useMemo(() => (shown ? toFlow(shown, selected, { pinned, devices }) : { nodes: [], edges: [] }), [shown, selected, pinned, devices])
  const selNode = shown?.nodes.find((n) => n.id === selected)
  const selDevices = devices.edges.filter((e) => e.source === selected)

  if (!caseId) return <><PageHeader title="Call Graph" /><NeedCase /></>

  const reset = (next: GraphForm) => { setApplied(next); setSelected(null); setExpanded([]); setExpandError(null); setShowAll(false) }
  const moreCount = (form.depth !== '1' ? 1 : 0) + (form.comm_category ? 1 : 0) + (form.min_records !== '1' ? 1 : 0) + (showDevices ? 1 : 0) + (scope !== 'all' ? 1 : 0)
  const onEdgeClick = (_: unknown, edge: Edge) => {
    const e = edge.data as EdgeData
    openRecords({
      title: `${e.source} → ${e.target}${e.device ? ' (device association)' : e.direction_known ? '' : ' (direction not recorded)'}`,
      subtitle: `${e.record_count} record(s)${e.first_observed ? `, ${fmtDateTime(e.first_observed)} – ${fmtDateTime(e.last_observed)}` : ''}`,
      recordIds: e.record_ids,
      truncatedNote: e.record_ids_truncated ? 'Only the first record ids of this edge are listed.' : '',
    })
  }
  const togglePin = (id: string) => setPinned((p) => { const n = new Set(p); if (n.has(id)) n.delete(id); else n.add(id); return n })
  const expand = async (id: string) => {
    setExpandError(null)
    try {
      const g = await api.graph({ case_id: caseId, number: id, depth: 1, comm_category: applied.comm_category, min_records: applied.min_records,
        start_date: applied.start_date, end_date: applied.end_date })
      setExpanded((x) => [...x, g])
    } catch {
      setExpandError('The contacts of this number could not be loaded.')
    }
  }
  const stamp = () => `graph_${caseId}`

  return (
    <div className="stack">
      <PageHeader title="Call Graph" description="Who communicated with whom. Click a number or a link for details." />
      <Card>
        <form onSubmit={(e) => { e.preventDefault(); reset(form) }}>
          <div className="filters">
            <Field label="Target type">
              <select value={form.entity_type} onChange={set('entity_type')}>
                <option value="number">Phone number</option><option value="imei">IMEI</option><option value="imsi">IMSI</option>
              </select>
            </Field>
            <Field label="Target number, IMEI or IMSI">
              <NumberInput value={form.number} onChange={set('number')} suggestions={form.entity_type === 'number' ? active : []}
                           placeholder="Empty = whole case" />
            </Field>
            <DateRange value={form} onChange={setForm} />
          </div>
          <details className="more-filters" open={moreOpen} onToggle={(e) => setMoreOpen(e.currentTarget.open)}>
            <summary>More options{moreCount > 0 && <span className="count-badge">{moreCount}</span>}</summary>
            <div className="filters">
              <Field label="Graph depth">
                <select value={form.depth} onChange={set('depth')} disabled={!form.number || form.entity_type !== 'number'}>
                  <option value="1">1 hop: direct contacts</option><option value="2">2 hops: contacts of contacts</option>
                </select>
              </Field>
              <Field label="Call type">
                <select value={form.comm_category} onChange={set('comm_category')}>
                  <option value="">All</option><option value="call">Calls</option><option value="sms">SMS</option>
                </select>
              </Field>
              <Field label="Min. records per link"><input type="number" min="1" value={form.min_records} onChange={set('min_records')} /></Field>
              <Field label="Link filter" hint={q.data?.focus_number ? '' : 'Needs a target number'}>
                <select value={scope} onChange={(e) => setScope(e.target.value)} disabled={!q.data?.focus_number}>
                  <option value="all">Direct and indirect</option><option value="direct">Direct links of the target</option>
                  <option value="indirect">Indirect links (between contacts)</option>
                </select>
              </Field>
              <label className="inline"><input type="checkbox" checked={showDevices} onChange={(e) => setShowDevices(e.target.checked)} /> Show IMEI and IMSI relationships</label>
              {showDevices && dev.error && <span className="error-inline" role="alert">{dev.error}</span>}
            </div>
          </details>
          <div className="filter-actions">
            <button className="btn btn-primary" type="submit"><RefreshCw size={14} aria-hidden="true" /> Build graph</button>
            {applied.number && (
              <button type="button" className="btn" onClick={() => { const f = { ...form, number: '', entity_type: 'number', depth: '1' }; setForm(f); reset(f) }}>
                Show whole case
              </button>
            )}
          </div>
        </form>
      </Card>
      {!byNumber && <p className="muted">The call graph is drawn for phone numbers. The IMEI / IMSI relationships of this target are listed below.</p>}
      {byNumber && !ready && <p className="muted">Loading…</p>}
      {byNumber && ready && <DataState {...q} onRetry={q.reload} isEmpty={(d) => !d.nodes.length} emptyTitle="No communication found"
                 emptyText="No records match the selected number, time range and call type. Nothing is drawn.">
        {(g) => shown && scoped && (
          <div className={`split-view ${selNode ? 'with-details' : ''}`}>
            <div>
              <div className="graph-toolbar">
                <span className="muted small">{shown.nodes.length} numbers{devices.nodes.length ? `, ${devices.nodes.length} devices/SIMs` : ''}, {shown.edges.length} links
                  {g.truncated ? ' (limited – narrow the filters)' : ''}{expanded.length ? ` · ${expanded.length} expanded` : ''}.
                  {hidden > 0 && <> Showing the {shown.nodes.length} busiest of {shown.nodes.length + hidden} numbers. <button type="button" className="btn btn-sm btn-link" onClick={() => setShowAll(true)}>Show all</button></>}
                  {showAll && !shown.focus_number && scoped.nodes.length > WHOLE_CASE_MAX && <> <button type="button" className="btn btn-sm btn-link" onClick={() => setShowAll(false)}>Show only the busiest</button></>}</span>
                <span className="spacer" />
                <button className="btn btn-sm" onClick={() => download(`${stamp()}.json`, JSON.stringify({ case_id: caseId, nodes: shown.nodes, links: shown.edges, devices }, null, 2), 'application/json')}>
                  <Download size={13} aria-hidden="true" /> Export JSON</button>
                <button className="btn btn-sm" onClick={() => download(`${stamp()}_links.csv`, graphCsv(shown, devices), 'text/csv')}>
                  <Download size={13} aria-hidden="true" /> Export links (CSV)</button>
              </div>
              <div className="graph-wrap">
                <ReactFlow key={`${applied.number}|${shown.nodes.length}|${shown.edges.length}|${devices.nodes.length}`} nodes={flow.nodes} edges={flow.edges} nodeTypes={nodeTypes}
                           fitView fitViewOptions={{ padding: 0.12, maxZoom: 1.1 }} minZoom={0.1}
                           onNodeClick={(_, n) => setSelected(n.type === 'number' ? n.id : null)} onEdgeClick={onEdgeClick}
                           onPaneClick={() => setSelected(null)} nodesConnectable={false} proOptions={{ hideAttribution: true }}>
                  <Background color="var(--grid)" />
                  <Controls showInteractive={false} />
                </ReactFlow>
              </div>
              <ul className="legend" aria-label="Node legend">
                {shown.focus_number && <li><span className="swatch swatch-target" />Target</li>}
                <li><span className="swatch" style={{ border: '2px solid var(--series-1)' }} />Number in the data</li>
                <li><span className="swatch" style={{ border: '2px dashed var(--axis)' }} />Unknown contact</li>
                {shown.nodes.some((n) => n.analyst_label === 'suspect') && <li><span className="swatch swatch-suspect" />Suspect</li>}
                {shown.nodes.some((n) => n.analyst_label === 'associate') && <li><span className="swatch swatch-associate" />Associate</li>}
                {shown.nodes.some((n) => n.analyst_label === 'person_of_interest') && <li><span className="swatch swatch-poi" />Person of interest</li>}
                {shown.nodes.some((n) => n.identity_status === 'verified') && <li><span className="swatch" style={{ border: '2px solid var(--status-good)' }} />Identity verified</li>}
                {devices.nodes.some((d) => d.kind === 'imei') && <li><span className="swatch" style={{ border: '2px solid var(--series-2)', borderRadius: 2 }} />IMEI</li>}
                {devices.nodes.some((d) => d.kind === 'imsi') && <li><span className="swatch" style={{ border: '2px solid var(--series-3)', borderRadius: 2 }} />IMSI</li>}
                {pinned.size > 0 && <li><span className="swatch swatch-pin" />Pinned</li>}
              </ul>
              <details className="how-to-read">
                <summary>How to read this graph</summary>
                <p className="muted small">An arrow points from the originating number to the receiving one; a dashed line means the direction was not recorded; the number on a line is its record count.</p>
                <Disclaimer>{g.identity_note} {g.direction_note}</Disclaimer>
              </details>
              {pinned.size > 0 && (
                <p className="muted small">Pinned: {[...pinned].join(', ')} <button className="btn btn-sm btn-link" onClick={() => setPinned(new Set())}>Clear pins</button></p>
              )}
            </div>
            {selNode && (
              <aside className="details" aria-label="Selected number">
                <header className="details-head"><h3 className="mono">{selNode.id}</h3>
                  <button className="btn btn-sm" onClick={() => setSelected(null)}>Close</button></header>
                <div className="row node-actions">
                  <button className="btn btn-sm" onClick={() => expand(selNode.id)}><Expand size={13} aria-hidden="true" /> Expand</button>
                  <button className="btn btn-sm" aria-pressed={pinned.has(selNode.id)} onClick={() => togglePin(selNode.id)}>
                    {pinned.has(selNode.id) ? <PinOff size={13} aria-hidden="true" /> : <Pin size={13} aria-hidden="true" />}{pinned.has(selNode.id) ? 'Unpin' : 'Pin'}</button>
                  <button className="btn btn-sm" onClick={() => { const f = { ...form, number: selNode.id, entity_type: 'number' }; setForm(f); reset(f) }}>
                    <Target size={13} aria-hidden="true" /> Make target</button>
                </div>
                {expandError && <p className="error-inline" role="alert">{expandError}</p>}
                <dl className="kv">
                  <div><dt>Observed role</dt><dd>{selNode.observed_role.replace('_', ' ')}{selNode.is_focus ? ' (target)' : ''}</dd></div>
                  <div><dt>Identity</dt><dd>{selNode.identity_status}</dd></div>
                  <div><dt>Recorded as</dt><dd>{selNode.raw_values.join(', ')}</dd></div>
                  <div><dt>Records in view</dt><dd>{selNode.record_count}</dd></div>
                  <div><dt>Outgoing links</dt><dd>{selNode.out_degree}</dd></div>
                  <div><dt>Incoming links</dt><dd>{selNode.in_degree}</dd></div>
                </dl>
                <LabelEditor key={`${caseId}|${selNode.id}`} caseId={caseId} node={selNode}
                             onChanged={(v) => setLabelOv((o) => ({ ...o, [`${caseId}|${selNode.id}`]: v }))} />
                <h4>Relationships and evidence</h4>
                <ul className="notes">
                  {shown.edges.filter((e) => e.source === selNode.id || e.target === selNode.id).map((e) => (
                    <li key={e.id}>{e.source === selNode.id ? `→ ${e.target}` : `← ${e.source}`}: {e.record_count} record(s),
                      {' '}{fmtDuration(e.total_duration_seconds)} <EvidenceButton recordIds={e.record_ids} count={e.record_count}
                        title={`${e.source} → ${e.target}`} label="records" /></li>
                  ))}
                </ul>
                <h4>IMEI and IMSI</h4>
                {!showDevices ? <p className="muted small">Switch on “Show IMEI and IMSI relationships” to list the devices and SIMs of this number.</p>
                  : dev.loading ? <p className="muted small">Loading…</p>
                  : selDevices.length === 0 ? <p className="muted small">No IMEI or IMSI was recorded for this number in the selected period.</p> : (
                    <ul className="notes">
                      {selDevices.map((d) => (
                        <li key={d.id}><span className="mono">{d.target.toUpperCase().replace(':', ' ')}</span>: {d.record_count} record(s){' '}
                          <EvidenceButton recordIds={d.record_ids} count={d.record_count} title={`${selNode.id} – ${d.target}`} label="records" /></li>
                      ))}
                    </ul>
                  )}
              </aside>
            )}
          </div>
        )}
      </DataState>}
      {applied.number.trim() && (
        <AssociationsPanel caseId={caseId} entity={applied.number.trim()} entityType={applied.entity_type} maxDepth={assocDepth} onDepth={setAssocDepth}
                           startDate={applied.start_date} endDate={applied.end_date} labelStamp={JSON.stringify(caseOv)} />
      )}
    </div>
  )
}
