import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import type { GraphNode, GraphResponse } from '../../types/cdr-search/types'
import type { MockedApi } from './utils'

vi.mock('../../api/cdr-search/client', async (orig) => {
  const actual = await orig<typeof import('../../api/cdr-search/client')>()
  return {
    ...actual,
    api: { setLabel: vi.fn(), clearLabel: vi.fn(), labelHistory: vi.fn() },
  }
})

const { api: apiModule } = await import('../../api/cdr-search/client')
const api = apiModule as unknown as MockedApi
const { LabelEditor, LABELS, applyLabels, labelOf, toFlow } = await import('../../pages/cdr-search/CallGraph')

const node = (id: string, extra: Partial<GraphNode> = {}): GraphNode => ({ id, label: id, raw_values: [id], is_focus: false, observed_role: 'counterparty_only',
  identity_status: 'unverified', record_count: 1, in_degree: 0, out_degree: 0, analyst_label: null, ...extra })
const GRAPH: GraphResponse = { case_id: 'C1', truncated: false, direction_note: '', identity_note: '', focus_number: 'A',
  nodes: [node('A', { is_focus: true, observed_role: 'served_subscriber' }), node('B'), node('C')], edges: [] }

beforeEach(() => { vi.clearAllMocks() })

describe('Analyst labels on the graph', () => {
  it('offers exactly suspect, associate and person of interest', () => {
    expect(LABELS.map((l) => l.id)).toEqual(['suspect', 'associate', 'person_of_interest'])
    expect(labelOf('associate')?.text).toBe('Associate')
    expect(labelOf(null)).toBeUndefined()
  })

  it('overlays a saved or cleared label on the nodes the API returned and invents nothing', () => {
    const out = applyLabels(GRAPH, { B: { label: 'suspect', note: 'n', set_by: 'a1', set_at: '2026-11-17T00:00:00Z' }, A: null, Z: { label: 'associate' } })
    expect(out.nodes.map((n) => [n.id, n.analyst_label])).toEqual([['A', null], ['B', 'suspect'], ['C', null]])
    expect(out.nodes.find((n) => n.id === 'B')?.analyst_label_set_by).toBe('a1')
    expect(applyLabels(GRAPH, {})).toBe(GRAPH)
    expect(applyLabels(GRAPH, undefined)).toBe(GRAPH)
  })

  it('keeps the label with the node data that is drawn', () => {
    const labelled = applyLabels(GRAPH, { B: { label: 'person_of_interest' } })
    const flow = toFlow(labelled, null)
    const dataOf = (id: string) => flow.nodes.find((n) => n.id === id)?.data as { node: GraphNode }
    expect(dataOf('B').node.analyst_label).toBe('person_of_interest')
    expect(dataOf('C').node.analyst_label).toBeNull()
  })
})

describe('Label editor', () => {
  it('saves a label with its note and reports it', async () => {
    api.setLabel.mockResolvedValue({ number: 'B', label: 'suspect', note: 'seen twice', set_by: 'a1', set_at: '2026-11-17T00:00:00Z' })
    const onChanged = vi.fn()
    render(<LabelEditor caseId="C1" node={node('B')} onChanged={onChanged} />)
    expect(screen.getByText(/No label: shown as recorded in the data/)).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Clear label' })).toBeDisabled()
    await userEvent.type(screen.getByLabelText(/Note/), 'seen twice')
    await userEvent.click(screen.getByRole('button', { name: 'Mark as suspect' }))
    await waitFor(() => expect(onChanged).toHaveBeenCalledWith({ label: 'suspect', note: 'seen twice', set_by: 'a1', set_at: '2026-11-17T00:00:00Z' }))
    expect(api.setLabel).toHaveBeenCalledWith({ case_id: 'C1' }, { number: 'B', label: 'suspect', note: 'seen twice' })
  })

  it('shows the current label, who set it, and clears it', async () => {
    api.clearLabel.mockResolvedValue({ number: 'B', label: null })
    const onChanged = vi.fn()
    render(<LabelEditor caseId="C1" node={node('B', { analyst_label: 'associate', analyst_label_set_by: 'a1' })} onChanged={onChanged} />)
    expect(screen.getByText(/Marked/)).toHaveTextContent('Marked associate by a1')
    expect(screen.getByRole('button', { name: 'Mark as associate' })).toHaveAttribute('aria-pressed', 'true')
    await userEvent.click(screen.getByRole('button', { name: 'Clear label' }))
    await waitFor(() => expect(onChanged).toHaveBeenCalledWith(null))
    expect(api.clearLabel).toHaveBeenCalledWith({ case_id: 'C1', number: 'B' })
  })

  it('shows the server message and does not change the graph when saving fails', async () => {
    api.setLabel.mockRejectedValue({ response: { status: 422, data: { detail: 'The number has no canonical in-msisdn.v1 number.' } } })
    const onChanged = vi.fn()
    render(<LabelEditor caseId="C1" node={node('B')} onChanged={onChanged} />)
    await userEvent.click(screen.getByRole('button', { name: 'Mark as person of interest' }))
    expect(await screen.findByRole('alert')).toHaveTextContent('canonical')
    expect(onChanged).not.toHaveBeenCalled()
  })

  it('lists the history newest first', async () => {
    api.labelHistory.mockResolvedValue({ events: [
      { event_id: 2, set_at: '2026-11-17T02:00:00Z', set_by: 'a2', label: null, note: null },
      { event_id: 1, set_at: '2026-11-17T01:00:00Z', set_by: 'a1', label: 'suspect', note: 'tip' },
    ] })
    render(<LabelEditor caseId="C1" node={node('B')} onChanged={() => {}} />)
    await userEvent.click(screen.getByRole('button', { name: 'Label history' }))
    const items = await screen.findAllByRole('listitem')
    expect(items[0]).toHaveTextContent('label cleared')
    expect(items[1]).toHaveTextContent('Suspect – tip')
  })
})
