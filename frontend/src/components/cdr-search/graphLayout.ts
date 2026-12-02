// Deterministic radial layout for communication graphs (no randomness, so the
// same data always renders the same picture).
import type { LayoutEdge, LayoutNode, Point } from '../../types/cdr-search/types'

/**
 * @param nodes  [{id, ...}]
 * @param edges  [{source, target}]
 * @param focusId optional centre node
 * @returns Map id -> {x, y}
 */
export function radialLayout(nodes: LayoutNode[], edges: LayoutEdge[], focusId?: string | null): Map<string, Point> {
  const pos = new Map<string, Point>()
  if (!nodes.length) return pos
  const adj = new Map<string, Set<string>>(nodes.map((n) => [n.id, new Set<string>()]))
  edges.forEach((e) => { adj.get(e.source)?.add(e.target); adj.get(e.target)?.add(e.source) })
  const degree = (id: string) => adj.get(id)?.size || 0

  let centre: string | null = focusId && adj.has(focusId) ? focusId : null
  if (!centre) centre = [...nodes].sort((a, b) => degree(b.id) - degree(a.id) || a.id.localeCompare(b.id))[0].id
  const start: string = centre

  // BFS rings from the centre; unreachable nodes go on an outer ring.
  const ring = new Map<string, number>([[start, 0]])
  const queue: string[] = [start]
  while (queue.length) {
    const cur = queue.shift() as string
    const depth = ring.get(cur) as number
    adj.get(cur)?.forEach((n) => { if (!ring.has(n)) { ring.set(n, depth + 1); queue.push(n) } })
  }
  const maxRing = Math.max(0, ...ring.values())
  nodes.forEach((n) => { if (!ring.has(n.id)) ring.set(n.id, maxRing + 1) })

  const rings = new Map<number, string[]>()
  ;[...ring.entries()].sort((a, b) => a[0].localeCompare(b[0])).forEach(([id, r]) => {
    if (!rings.has(r)) rings.set(r, [])
    rings.get(r)?.push(id)
  })
  rings.forEach((ids, r) => {
    if (r === 0) { pos.set(ids[0], { x: 0, y: 0 }); return }
    const radius = Math.max(220 * r, (ids.length * 150) / (2 * Math.PI))
    ids.forEach((id, i) => {
      const a = (2 * Math.PI * i) / ids.length - Math.PI / 2 + (r % 2 ? 0 : Math.PI / ids.length)
      pos.set(id, { x: Math.round(radius * Math.cos(a)), y: Math.round(radius * Math.sin(a)) })
    })
  })
  return pos
}

const NODE_W = 150
const NODE_H = 56

interface LaidGroup {
  pos: Map<string, Point>
  minX: number
  minY: number
  w: number
  h: number
}

/**
 * Layout for graphs that may consist of several unconnected groups: every connected group is laid out on its
 * own (radial, around the target when it is in the group) and the groups are packed side by side in rows, the
 * biggest first. A graph with one group is laid out exactly as radialLayout does.
 */
export function componentLayout(nodes: LayoutNode[], edges: LayoutEdge[], focusId?: string | null, gap = 120): Map<string, Point> {
  if (!nodes.length) return new Map()
  const adj = new Map<string, Set<string>>(nodes.map((n) => [n.id, new Set<string>()]))
  edges.forEach((e) => { adj.get(e.source)?.add(e.target); adj.get(e.target)?.add(e.source) })
  const seen = new Set<string>()
  const groups: string[][] = []
  nodes.forEach((n) => {
    if (seen.has(n.id)) return
    const ids: string[] = []
    const queue: string[] = [n.id]
    seen.add(n.id)
    while (queue.length) {
      const cur = queue.shift() as string
      ids.push(cur)
      adj.get(cur)?.forEach((m) => { if (!seen.has(m)) { seen.add(m); queue.push(m) } })
    }
    groups.push(ids)
  })
  if (groups.length === 1) return radialLayout(nodes, edges, focusId)

  groups.sort((a, b) => b.length - a.length || a[0].localeCompare(b[0]))
  const laid: LaidGroup[] = groups.map((ids) => {
    const set = new Set(ids)
    const pos = radialLayout(ids.map((id) => ({ id })), edges.filter((e) => set.has(e.source) && set.has(e.target)), focusId && set.has(focusId) ? focusId : null)
    const xs = [...pos.values()].map((p) => p.x)
    const ys = [...pos.values()].map((p) => p.y)
    const minX = Math.min(...xs) - NODE_W / 2
    const minY = Math.min(...ys) - NODE_H / 2
    return { pos, minX, minY, w: Math.max(...xs) + NODE_W / 2 - minX, h: Math.max(...ys) + NODE_H / 2 - minY }
  })
  const rowWidth = Math.max(laid[0].w, 2600)
  const out = new Map<string, Point>()
  let x = 0
  let y = 0
  let rowH = 0
  laid.forEach((g) => {
    if (x > 0 && x + g.w > rowWidth) { x = 0; y += rowH + gap; rowH = 0 }
    g.pos.forEach((p, id) => out.set(id, { x: Math.round(p.x - g.minX + x), y: Math.round(p.y - g.minY + y) }))
    x += g.w + gap
    rowH = Math.max(rowH, g.h)
  })
  return out
}
