import { screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { renderWithProviders, type MockedApi } from './utils'

vi.mock('../../api/cdr-search/client', async (orig) => {
  const actual = await orig<typeof import('../../api/cdr-search/client')>()
  return { ...actual, api: { cases: vi.fn(), deviceAssociations: vi.fn(), topContacts: vi.fn(), search: vi.fn() } }
})

const { api: apiModule } = await import('../../api/cdr-search/client')
const api = apiModule as unknown as MockedApi
const { default: DeviceAssociations, flaggedGraph, span } = await import('../../pages/cdr-search/DeviceAssociations')

const T1 = '2026-10-01T03:30:00Z'; const T2 = '2026-10-01T07:30:00Z'
const dev = (value: string, n = 2, extra = {}) => ({ value, record_count: n, first_observed: T1, last_observed: T2, supporting_record_ids: [`r-${value}`], ...extra })
const num = (number: string, imeis: string[], extra = {}) => ({ number, imei_count: imeis.length, imsi_count: 1, multiple_imeis: imeis.length > 1, changes: imeis.length > 1 ? 1 : 0,
  imeis: imeis.map((i) => dev(i)), imsis: [dev(`IMSI-${number}`)], timeline: imeis.map((i) => ({ imei: i, from: T1, to: T2, record_count: 2, first_record_id: `f-${i}` })),
  records_without_imei: 0, ...extra })

const ONE_TO_ONE = {
  number_to_imeis: [num('9000000001', ['IMEI1']), num('9000000002', ['IMEI2'])],
  imei_to_numbers: [{ imei: 'IMEI1', number_count: 1, multiple_numbers: false, numbers: [dev('9000000001')] },
    { imei: 'IMEI2', number_count: 1, multiple_numbers: false, numbers: [dev('9000000002')] }],
  numbers_with_multiple_imeis: [], shared_imeis: [], notes: ['Associations are observed from a-party records only.'],
  graph: { nodes: [{ id: 'n1', type: 'number', label: '9000000001' }, { id: 'e1', type: 'imei', label: 'IMEI1' },
    { id: 'n2', type: 'number', label: '9000000002' }, { id: 'e2', type: 'imei', label: 'IMEI2' }],
  edges: [{ id: 'a', source: 'n1', target: 'e1', record_count: 2 }, { id: 'b', source: 'n2', target: 'e2', record_count: 2 }] },
}
const MULTI = {
  ...ONE_TO_ONE,
  number_to_imeis: [num('9000000001', ['IMEI1', 'IMEI3'], { records_without_imei: 4 }), num('9000000002', ['IMEI2'])],
  numbers_with_multiple_imeis: ['9000000001'],
  graph: { nodes: [...ONE_TO_ONE.graph.nodes, { id: 'e3', type: 'imei', label: 'IMEI3' }],
    edges: [...ONE_TO_ONE.graph.edges, { id: 'c', source: 'n1', target: 'e3', record_count: 1 }] },
}

beforeEach(() => {
  vi.clearAllMocks()
  api.cases.mockResolvedValue({ items: [{ case_id: 'CASE001', record_count: 10 }] })
  api.topContacts.mockResolvedValue({ contacts: [{ contact_number: '9000000001', total_count: 12 }] })
})

describe('Devices & SIMs helpers', () => {
  it('draws only the flagged numbers and IMEIs and what they are linked to', () => {
    const g = flaggedGraph(MULTI.graph, new Set(['9000000001']), new Set())
    expect(g.nodes.map((n) => n.id).sort()).toEqual(['e1', 'e3', 'n1'])
    expect(g.edges).toHaveLength(2)
    expect(flaggedGraph(ONE_TO_ONE.graph, new Set(), new Set()).nodes).toEqual([])
  })

  it('gives the first and last observation of a list', () => {
    expect(span([{ first_observed: '2026-10-02', last_observed: '2026-10-03' }, { first_observed: '2026-10-01', last_observed: '2026-10-05' }]))
      .toEqual({ first: '2026-10-01', last: '2026-10-05' })
    expect(span([])).toEqual({ first: null, last: null })
  })
})

describe('Devices & SIMs page', () => {
  it('says there is nothing to draw when every number and IMEI is one-to-one, without a duplicate card', async () => {
    api.deviceAssociations.mockResolvedValue(ONE_TO_ONE)
    renderWithProviders(<DeviceAssociations />)
    expect(await screen.findByText(/there is no relationship to draw/)).toBeInTheDocument()
    expect(screen.getByRole('heading', { level: 1, name: 'Devices & SIMs' })).toBeInTheDocument()
    expect(screen.queryByText('Multiple associations')).toBeNull()
    expect(screen.queryByText('Worth a look')).toBeNull()
    expect(screen.queryByText('Number ↔ IMEI relationships')).toBeNull()
    expect(screen.queryByRole('columnheader', { name: /Device timeline|No IMEI/ })).toBeNull()
    expect(screen.getByRole('columnheader', { name: /First – last seen/ })).toBeInTheDocument()
  })

  it('lists what is worth a look, draws the flagged part and keeps the handset changes under the number', async () => {
    api.deviceAssociations.mockResolvedValue(MULTI)
    renderWithProviders(<DeviceAssociations />)
    expect(await screen.findByText('Worth a look')).toBeInTheDocument()
    expect(screen.getByText('Number ↔ IMEI relationships')).toBeInTheDocument()
    expect(screen.getByText('1 change(s) of handset')).toBeInTheDocument()
    expect(screen.getByText(/4 record\(s\) of these numbers carry no IMEI/)).toBeInTheDocument()
  })

  it('switches between the list by number and by IMEI, and can limit it to multiple associations', async () => {
    api.deviceAssociations.mockResolvedValue({ ...MULTI, imei_to_numbers: [...MULTI.imei_to_numbers,
      { imei: 'IMEI9', number_count: 2, multiple_numbers: true, numbers: [dev('9000000001'), dev('9000000002')] }], shared_imeis: [{ imei: 'IMEI9', number_count: 2 }] })
    renderWithProviders(<DeviceAssociations />)
    await screen.findByText('Devices and SIMs')
    expect(screen.getByRole('columnheader', { name: 'Number' })).toBeInTheDocument()
    await userEvent.click(screen.getByRole('button', { name: 'By IMEI' }))
    expect(screen.getByRole('columnheader', { name: 'IMEI' })).toBeInTheDocument()
    expect(screen.getAllByRole('row')).toHaveLength(1 + 3)
    await userEvent.click(screen.getByLabelText('Only multiple associations'))
    expect(screen.getAllByRole('row')).toHaveLength(1 + 1)
  })

  it('suggests the most active numbers in the number box', async () => {
    api.deviceAssociations.mockResolvedValue(ONE_TO_ONE)
    renderWithProviders(<DeviceAssociations />)
    const input = await screen.findByLabelText('Number')
    await waitFor(() => expect(input.getAttribute('list')).toBeTruthy())
    expect((document.getElementById(input.getAttribute('list') as string) as HTMLElement).querySelector('option')?.getAttribute('label')).toBe('9000000001 · 12 records')
  })
})
