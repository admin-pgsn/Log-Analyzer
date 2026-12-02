import { describe, expect, it } from 'vitest'
import { deviceLinks, filterScope, graphCsv, limitNodes, mergeGraphs, toFlow } from '../../pages/cdr-search/CallGraph'
import { componentLayout } from '../../components/cdr-search/graphLayout'
import type { DeviceAssociationsResponse, GraphEdge, GraphNode, GraphResponse } from '../../types/cdr-search/types'

const node = (id: string, extra: Partial<GraphNode> = {}): GraphNode => ({ id, label: id, raw_values: [id], is_focus: false, observed_role: 'counterparty_only',
  identity_status: 'unverified', record_count: 1, in_degree: 0, out_degree: 0, ...extra })
const edge = (a: string, b: string, n = 1): GraphEdge => ({ id: `${a}>${b}`, source: a, target: b, direction_known: true, record_count: n, call_count: n, sms_count: 0,
  other_count: 0, total_duration_seconds: 60 * n, first_observed: '2026-10-01T03:15:00Z', last_observed: '2026-10-01T04:15:00Z', record_ids: ['r1'],
  record_ids_truncated: false })
/** A graph answer with the fields a test does not care about filled in. */
const graph = (p: Partial<GraphResponse>): GraphResponse => ({ case_id: 'C1', focus_number: null, nodes: [], edges: [], truncated: false,
  direction_note: '', identity_note: '', ...p })
const GRAPH = graph({
  focus_number: 'A', nodes: [node('A', { is_focus: true, observed_role: 'served_subscriber' }), node('B'), node('C')],
  edges: [edge('A', 'B', 2), edge('B', 'C')],
})

describe('Call Graph helpers', () => {
  it('merges an expanded graph without duplicating or inventing nodes and keeps the target', () => {
    const merged = mergeGraphs(GRAPH, [graph({ nodes: [node('B', { is_focus: true }), node('D')], edges: [edge('A', 'B', 9), edge('B', 'D')] })])
    expect(merged.nodes.map((n) => n.id)).toEqual(['A', 'B', 'C', 'D'])
    expect(merged.nodes.filter((n) => n.is_focus).map((n) => n.id)).toEqual(['A'])
    expect(merged.edges.map((e) => e.id)).toEqual(['A>B', 'B>C', 'B>D'])
    expect(merged.edges.find((e) => e.id === 'A>B')?.record_count).toBe(2)  // the first answer wins
  })

  it('separates direct links of the target from indirect links', () => {
    expect(filterScope(GRAPH, 'direct').edges.map((e) => e.id)).toEqual(['A>B'])
    expect(filterScope(GRAPH, 'indirect').edges.map((e) => e.id)).toEqual(['B>C'])
    expect(filterScope(GRAPH, 'all')).toBe(GRAPH)
    expect(filterScope({ ...GRAPH, focus_number: null }, 'direct')).toEqual({ ...GRAPH, focus_number: null })
  })

  it('draws the target at the centre of the layout', () => {
    const { nodes } = toFlow(GRAPH, null)
    expect(nodes.find((n) => n.id === 'A')?.position).toEqual({ x: 0, y: 0 })
  })

  it('adds IMEI / IMSI nodes only for numbers in the graph and only from the API result', () => {
    const assoc = { number_to_imeis: [
      { number: 'A', imeis: [{ value: '356938035643809', record_count: 2, supporting_record_ids: ['r1'] }], imsis: [{ value: '429011234567890', record_count: 2, supporting_record_ids: ['r1'] }] },
      { number: 'Z', imeis: [{ value: '111', record_count: 1, supporting_record_ids: [] }], imsis: [] },
    ] } as unknown as DeviceAssociationsResponse
    const d = deviceLinks(assoc, new Set(['A', 'B']))
    expect(d.nodes.map((n) => n.id)).toEqual(['imei:356938035643809', 'imsi:429011234567890'])
    expect(d.edges.map((e) => e.source)).toEqual(['A', 'A'])
    expect(deviceLinks(null, new Set(['A']))).toEqual({ nodes: [], edges: [] })
  })

  it('exports a formula-safe CSV of the links on screen', () => {
    const csv = graphCsv(graph({ edges: [edge('=cmd', 'B')] }), { nodes: [], edges: [] })
    const lines = csv.split('\n')
    expect(lines[0]).toBe('"source","target","kind","records","calls","sms","total_duration_seconds","first_observed","last_observed"')
    expect(lines[1].startsWith('"\'=cmd","B","directed","1"')).toBe(true)
  })
})

describe('Call Graph layout for several groups', () => {
  const ids = (n: number, p: string) => Array.from({ length: n }, (_, i) => ({ id: `${p}${i}` }))
  const star = (hub: string, leaves: Array<{ id: string }>) => leaves.map((l) => ({ source: hub, target: l.id }))

  it('lays each connected group out on its own so groups do not overlap', () => {
    const a = ids(6, 'a'); const b = ids(4, 'b'); const lone = ids(2, 'c')
    const nodes = [...a, ...b, ...lone]
    const edges = [...star('a0', a.slice(1)), ...star('b0', b.slice(1))]
    const pos = componentLayout(nodes, edges, null)
    expect(pos.size).toBe(nodes.length)
    expect(new Set([...pos.values()].map((p) => `${p.x},${p.y}`)).size).toBe(nodes.length)  // no two nodes share a spot
    const box = (prefix: string) => { const ps = [...pos].filter(([id]) => id.startsWith(prefix)).map(([, p]) => p); return { x0: Math.min(...ps.map((p) => p.x)), x1: Math.max(...ps.map((p) => p.x)), y0: Math.min(...ps.map((p) => p.y)), y1: Math.max(...ps.map((p) => p.y)) } }
    const A = box('a'); const B = box('b')
    expect(A.x1 < B.x0 || B.x1 < A.x0 || A.y1 < B.y0 || B.y1 < A.y0).toBe(true)  // the two stars are apart
  })

  it('is deterministic and keeps a single group centred on the target', () => {
    const n = ids(4, 'n')
    const edges = star('n0', n.slice(1))
    expect(componentLayout(n, edges, 'n0').get('n0')).toEqual({ x: 0, y: 0 })
    expect([...componentLayout(n, edges, 'n0')]).toEqual([...componentLayout(n, edges, 'n0')])
  })

  it('shows only the busiest numbers of a big graph and says how many are left out', () => {
    // Minimal graphs on purpose: limitNodes only reads id, record_count, source and target.
    const nodes = Array.from({ length: 40 }, (_, i) => ({ id: `n${String(i).padStart(2, '0')}`, record_count: i }))
    const edges = [{ source: 'n39', target: 'n38' }, { source: 'n39', target: 'n00' }]
    const r = limitNodes({ nodes, edges } as unknown as GraphResponse, 30)
    expect(r.hidden).toBe(10)
    expect(r.graph.nodes).toHaveLength(30)
    expect(r.graph.nodes.some((x) => x.id === 'n39')).toBe(true)
    expect(r.graph.nodes.some((x) => x.id === 'n00')).toBe(false)
    expect(r.graph.edges).toEqual([{ source: 'n39', target: 'n38' }])  // a link to a hidden number is not drawn
    expect(limitNodes({ nodes: nodes.slice(0, 5), edges: [] } as unknown as GraphResponse, 30).hidden).toBe(0)
  })
})
