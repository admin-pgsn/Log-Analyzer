import { useMemo, useState } from 'react'
import { Background, Controls, Handle, MarkerType, Position, ReactFlow, type Edge, type Node, type NodeProps } from '@xyflow/react'
import { api } from '../../api/cdr-search/client'
import { Card, Disclaimer, EvidenceButton } from './Common'
import { DataState, Notes } from './DataState'
import { radialLayout } from './graphLayout'
import { useApi } from '../../hooks/cdr-search/useApi'
import { fmtDateTime } from '../../lib/cdr-search/format'
import { labelOf } from '../../lib/cdr-search/labels'
import type { LinkEntity, LinksResponse, PersonOfInterestLink, Relationship } from '../../types/cdr-search/types'

/** Analyst label per entity id (`number:<value>`), as far as one is set. */
type LabelMap = Record<string, string | null | undefined>

const REL_LABEL: Record<string, string> = {
  communicated_with: 'Communicated with', used_imei: 'Recorded with IMEI', used_imsi: 'Recorded with IMSI',
  shared_device_identifier: 'Shared IMEI (observed)', shared_sim_identifier: 'Shared IMSI (observed)',
  indirect_communication: 'Indirect via contacts', indirect_mixed: 'Indirect (mixed path)',
}

type EntityFlowNode = Node<{ entity: LinkEntity }, 'entity'>

function EntityNode({ data }: NodeProps<EntityFlowNode>) {
  const e = data.entity
  const lab = labelOf(e.analyst_label)
  return (
    <div className={`graph-node ${e.entity_type} ${e.is_start ? 'focus' : ''} ${lab ? lab.cls : ''}`}>
      <Handle type="target" position={Position.Top} style={{ opacity: 0 }} />
      <div className="mono">{e.value}</div>
      <div className="sub">{e.entity_type.toUpperCase()} · depth {e.depth}{lab ? ` · ${lab.text}` : ''}</div>
      <Handle type="source" position={Position.Bottom} style={{ opacity: 0 }} />
    </div>
  )
}
const nodeTypes = { entity: EntityNode }

/** Label badge for a number id (`number:<value>`); nothing for devices and unlabelled numbers. */
function LabelBadge({ id, labels }: { id: string; labels: LabelMap }) {
  const lab = labelOf(labels[id])
  return lab ? <span className={`tag label-badge ${lab.cls}`} title="Analyst label (the analyst's designation, not proven by the records)">{lab.text}</span> : null
}

export function relationshipsInvolvingLabelled(rows: Relationship[], labels: LabelMap): Relationship[] {
  return rows.filter((r) => (r.path || [r.source, r.target]).some((id) => labels[id]))
}

const short = (id: string): string => id.split(':').slice(1).join(':')

function RelTable({ rows, inferred, labels = {} }: { rows: Relationship[]; inferred?: boolean; labels?: LabelMap }) {
  if (!rows.length) return <p className="muted">None found.</p>
  return (
    <div className="table-wrap">
      <table className="table">
        <thead><tr>
          <th scope="col">From</th><th scope="col">To</th><th scope="col">Relationship</th>
          <th scope="col" className="num">Depth</th><th scope="col" className="num">Strength</th>
          <th scope="col">First observed</th><th scope="col">Last observed</th>
          {inferred && <th scope="col">Path</th>}<th scope="col">Evidence</th>
        </tr></thead>
        <tbody>{rows.map((r) => (
          <tr key={`${r.source}|${r.target}|${r.relationship_type}`} title={r.caveat || ''}>
            <td className="mono">{short(r.source)} <LabelBadge id={r.source} labels={labels} /></td>
            <td className="mono">{short(r.target)} <LabelBadge id={r.target} labels={labels} /></td>
            <td>{REL_LABEL[r.relationship_type] || r.relationship_type}</td>
            <td className="num">{r.traversal_depth}</td>
            <td className="num">{r.strength} <span className="muted small">({Math.round(r.strength_score * 100)}%)</span></td>
            <td>{fmtDateTime(r.first_observed)}</td><td>{fmtDateTime(r.last_observed)}</td>
            {inferred && <td className="small">{(r.path ?? []).map(short).join(' → ')}</td>}
            <td><EvidenceButton recordIds={r.supporting_record_ids} count={r.supporting_record_ids.length}
                                title={`${short(r.source)} – ${short(r.target)}`} /></td>
          </tr>
        ))}</tbody>
      </table>
    </div>
  )
}

function PoiTable({ rows }: { rows: PersonOfInterestLink[] }) {
  if (!rows.length) return <p className="muted">No labelled number is connected within this depth. Label numbers from the Call Graph (select a node).</p>
  return (
    <div className="table-wrap">
      <table className="table">
        <thead><tr><th scope="col">Number</th><th scope="col">Label</th><th scope="col">Connected</th><th scope="col">Via</th>
          <th scope="col" className="num">Depth</th><th scope="col" className="num">Strength</th><th scope="col">Evidence</th></tr></thead>
        <tbody>{rows.map((p) => (
          <tr key={p.entity_id} title={p.caveat || ''}>
            <td className="mono">{p.value}</td>
            <td><span className={`tag label-badge ${labelOf(p.analyst_label)?.cls || ''}`}>{labelOf(p.analyst_label)?.text || p.analyst_label}</span>{p.analyst_label_note ? <span className="muted small"> {p.analyst_label_note}</span> : null}</td>
            <td>{p.observation === 'direct' ? 'Directly' : 'Indirectly'} · {REL_LABEL[p.relationship_type] || p.relationship_type}</td>
            <td className="small">{p.path.map(short).join(' → ')}</td>
            <td className="num">{p.depth}</td><td className="num">{p.strength}</td>
            <td><EvidenceButton recordIds={p.supporting_record_ids} count={p.supporting_record_ids.length} title={`${short(p.path[0])} – ${p.value}`} /></td>
          </tr>
        ))}</tbody>
      </table>
    </div>
  )
}

interface AssociationsPanelProps {
  caseId: string
  entity: string
  entityType: string
  maxDepth: string | number
  onDepth?: (depth: string) => void
  startDate?: string
  endDate?: string
  labelStamp?: string | number
}

/** Direct and inferred (multi-hop) associations of a phone number, IMEI or IMSI. Used inside the Call Graph page (it has no page of its own). */
export function AssociationsPanel({ caseId, entity, entityType, maxDepth, onDepth, startDate, endDate, labelStamp = '' }: AssociationsPanelProps) {
  const [onlyLabelled, setOnlyLabelled] = useState(false)
  const params = { case_id: caseId, entity, entity_type: entityType, max_depth: maxDepth, start_date: startDate, end_date: endDate }
  const q = useApi<LinksResponse>(() => api.links(params), [caseId, entity, entityType, maxDepth, startDate, endDate, labelStamp], { enabled: Boolean(caseId && entity) })
  const labels = useMemo<LabelMap>(() => Object.fromEntries((q.data?.entities || []).filter((e) => e.analyst_label).map((e) => [e.id, e.analyst_label])), [q.data])

  const flow = useMemo<{ nodes: EntityFlowNode[]; edges: Edge[] }>(() => {
    if (!q.data) return { nodes: [], edges: [] }
    const ents = q.data.entities
    const rels = q.data.direct_relationships
    const pos = radialLayout(ents.map((e) => ({ id: e.id })), rels, q.data.start_entity.id)
    return {
      nodes: ents.map((e) => ({ id: e.id, type: 'entity' as const, position: pos.get(e.id) ?? { x: 0, y: 0 }, data: { entity: e } })),
      edges: rels.map((r) => ({
        id: `${r.source}|${r.target}`, source: r.source, target: r.target, label: String(r.strength),
        markerEnd: { type: MarkerType.ArrowClosed },
        style: { stroke: 'var(--text-muted)', strokeDasharray: r.relationship_type === 'communicated_with' ? undefined : '4 3' },
        labelStyle: { fill: 'var(--text-primary)', fontSize: 11 }, labelBgStyle: { fill: 'var(--surface-1)' },
      })),
    }
  }, [q.data])

  return (
    <section aria-label="Associations" data-section="associations">
      <div className="section-head">
        <h2 className="section-title">Associations of {entityType === 'number' ? 'the number' : entityType.toUpperCase()} (direct and indirect)</h2>
        {onDepth && (
          <label className="inline"><span>Association depth</span>
            <select value={maxDepth} onChange={(e) => onDepth(e.target.value)}>
              {[1, 2, 3, 4].map((d) => <option key={d} value={String(d)}>{d === 1 ? '1 hop' : `${d} hops`}</option>)}
            </select>
          </label>
        )}
      </div>
      <DataState {...q} onRetry={q.reload}>
        {(d) => (
          <>
            <Disclaimer>Direct relationships are observed in CDR records. Inferred relationships only show that a chain of
              observations connects two entities – they are not evidence of a direct relationship, and a shared device
              identifier is not proof of common ownership.</Disclaimer>
            <Notes notes={d.notes.slice(0, d.direct_relationships.length ? 0 : 1)} />
            {d.direct_relationships.length > 0 && (
              <div className="graph-wrap" style={{ height: 420 }}>
                <ReactFlow nodes={flow.nodes} edges={flow.edges} nodeTypes={nodeTypes} fitView minZoom={0.1}
                           nodesConnectable={false} proOptions={{ hideAttribution: true }}>
                  <Background color="var(--grid)" /><Controls showInteractive={false} />
                </ReactFlow>
              </div>
            )}
            <Card title={`Links to persons of interest (${(d.persons_of_interest || []).length})`}>
              <p className="muted small">Numbers you labelled as suspect, associate or person of interest that are connected to this {entityType === 'number' ? 'number' : entityType.toUpperCase()} within the chosen depth. The label is your designation; the connection is what the records show.</p>
              <PoiTable rows={d.persons_of_interest || []} />
            </Card>
            <label className="inline"><input type="checkbox" checked={onlyLabelled} onChange={(e) => setOnlyLabelled(e.target.checked)} /> Only relationships that involve a labelled number</label>
            <Card title={`Direct relationships (${onlyLabelled ? relationshipsInvolvingLabelled(d.direct_relationships, labels).length : d.direct_relationships.length})`}>
              <RelTable rows={onlyLabelled ? relationshipsInvolvingLabelled(d.direct_relationships, labels) : d.direct_relationships} labels={labels} />
            </Card>
            <Card title={`Inferred multi-hop associations (${onlyLabelled ? relationshipsInvolvingLabelled(d.inferred_relationships, labels).length : d.inferred_relationships.length})`}>
              <RelTable rows={onlyLabelled ? relationshipsInvolvingLabelled(d.inferred_relationships, labels) : d.inferred_relationships} inferred labels={labels} />
            </Card>
            {d.truncated && <Notes notes={[d.notes[d.notes.length - 1]]} />}
          </>
        )}
      </DataState>
    </section>
  )
}
