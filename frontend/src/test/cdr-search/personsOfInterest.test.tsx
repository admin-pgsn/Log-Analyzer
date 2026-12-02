import { screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import type { LinkEntity, Relationship } from '../../types/cdr-search/types'
import { renderWithProviders, type MockedApi } from './utils'

vi.mock('../../api/cdr-search/client', async (orig) => {
  const actual = await orig<typeof import('../../api/cdr-search/client')>()
  return { ...actual, api: { links: vi.fn(), cases: vi.fn() } }
})

const { api: apiModule } = await import('../../api/cdr-search/client')
const api = apiModule as unknown as MockedApi
const { AssociationsPanel, relationshipsInvolvingLabelled } = await import('../../components/cdr-search/Associations')

const A = '919810000001'; const B = '919810000002'; const C = '919810000003'; const D = '919810000004'
const N = (v: string) => `number:${v}`
const ent = (v: string, extra: Partial<LinkEntity> = {}): LinkEntity => ({ id: N(v), entity_type: 'number', value: v, depth: 1, is_start: false, analyst_label: null, analyst_label_note: null, ...extra })
const rel = (s: string, t: string, extra: Partial<Relationship> = {}): Relationship => ({ source: s, target: t, relationship_type: 'communicated_with', observation: 'direct', strength: 2, strength_score: 1,
  supporting_record_ids: ['R1'], supporting_record_count: 1, first_observed: '2026-10-01T03:00:00Z', last_observed: '2026-10-02T03:00:00Z', traversal_depth: 1, caveat: null, ...extra })

const RESULT = {
  case_id: 'C1', max_depth: 3, window: {}, truncated: false, notes: [],
  start_entity: ent(A, { is_start: true, depth: 0 }),
  entities: [ent(A, { is_start: true, depth: 0 }), ent(B, { analyst_label: 'suspect', analyst_label_note: 'seen twice' }),
    ent(C, { depth: 2, analyst_label: 'associate' }), ent(D, { depth: 1 })],
  direct_relationships: [rel(N(A), N(B)), rel(N(A), N(D)), rel(N(B), N(C), { traversal_depth: 2 })],
  inferred_relationships: [{ ...rel(N(A), N(C), { observation: 'inferred', relationship_type: 'indirect_communication', traversal_depth: 2 }), path: [N(A), N(B), N(C)], path_relationship_types: ['communicated_with', 'communicated_with'] }],
  persons_of_interest: [
    { entity_id: N(B), value: B, analyst_label: 'suspect', analyst_label_note: 'seen twice', depth: 1, observation: 'direct', relationship_type: 'communicated_with',
      path: [N(A), N(B)], strength: 2, supporting_record_ids: ['R1', 'R2'], supporting_record_count: 2, caveat: null },
    { entity_id: N(C), value: C, analyst_label: 'associate', analyst_label_note: null, depth: 2, observation: 'inferred', relationship_type: 'indirect_communication',
      path: [N(A), N(B), N(C)], strength: 1, supporting_record_ids: ['R3'], supporting_record_count: 1, caveat: 'No direct communication was observed.' },
  ],
}

beforeEach(() => {
  vi.clearAllMocks()
  api.cases.mockResolvedValue({ items: [{ case_id: 'C1', record_count: 10 }] })
})

describe('Links to persons of interest', () => {
  it('lists labelled numbers with how they are connected and their evidence', async () => {
    api.links.mockResolvedValue(RESULT)
    renderWithProviders(<AssociationsPanel caseId="C1" entity={A} entityType="number" maxDepth="3" startDate="" endDate="" />)
    const card = (await screen.findByText('Links to persons of interest (2)')).closest('section, div')
    expect(card).toBeTruthy()
    const rows = (await screen.findAllByRole('row')).filter((r) => within(r).queryByText(B) || within(r).queryByText(C))
    const text = (re: RegExp) => rows.find((r) => re.test(r.textContent || ''))
    expect(text(new RegExp(`${B}.*Suspect.*seen twice.*Directly`))).toBeTruthy()
    expect(text(new RegExp(`${C}.*Associate.*Indirectly`))).toBeTruthy()
    expect(screen.getAllByText(`${A} → ${B} → ${C}`).length).toBeGreaterThan(0)  // the chain behind the indirect link
  })

  it('says so when no labelled number is connected', async () => {
    api.links.mockResolvedValue({ ...RESULT, persons_of_interest: [], entities: RESULT.entities.map((e) => ({ ...e, analyst_label: null })) })
    renderWithProviders(<AssociationsPanel caseId="C1" entity={A} entityType="number" maxDepth="3" startDate="" endDate="" />)
    expect(await screen.findByText(/No labelled number is connected within this depth/)).toBeInTheDocument()
  })

  it('can limit the relationship tables to those that involve a labelled number', async () => {
    api.links.mockResolvedValue(RESULT)
    renderWithProviders(<AssociationsPanel caseId="C1" entity={A} entityType="number" maxDepth="3" startDate="" endDate="" />)
    expect(await screen.findByText('Direct relationships (3)')).toBeInTheDocument()
    await userEvent.click(screen.getByLabelText(/Only relationships that involve a labelled number/))
    await waitFor(() => expect(screen.getByText('Direct relationships (2)')).toBeInTheDocument())  // A-D has no labelled end
    expect(screen.getByText('Inferred multi-hop associations (1)')).toBeInTheDocument()
  })

  it('reloads when a label changes in the graph', async () => {
    api.links.mockResolvedValue(RESULT)
    const { rerender } = renderWithProviders(<AssociationsPanel caseId="C1" entity={A} entityType="number" maxDepth="3" startDate="" endDate="" labelStamp="{}" />)
    await screen.findByText('Links to persons of interest (2)')
    expect(api.links).toHaveBeenCalledTimes(1)
    rerender(<AssociationsPanel caseId="C1" entity={A} entityType="number" maxDepth="3" startDate="" endDate="" labelStamp='{"x":1}' />)
    await waitFor(() => expect(api.links).toHaveBeenCalledTimes(2))
  })

  it('filters by labelled numbers on any step of a path, never on devices alone', () => {
    const labels = { [N(B)]: 'suspect' }
    const rows = [rel(N(A), N(B)), rel(N(A), N(D)), { ...rel(N(A), N(C)), path: [N(A), N(B), N(C)] }]
    expect(relationshipsInvolvingLabelled(rows, labels).map((r) => r.target)).toEqual([N(B), N(C)])
    expect(relationshipsInvolvingLabelled(rows, {})).toEqual([])
  })
})
