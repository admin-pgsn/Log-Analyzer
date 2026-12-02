import { screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { renderWithProviders, type MockedApi } from './utils'

vi.mock('../../api/cdr-search/client', async (orig) => {
  const actual = await orig<typeof import('../../api/cdr-search/client')>()
  return { ...actual, api: { merge: vi.fn(), cases: vi.fn(), topContacts: vi.fn() } }
})

const { api: apiModule } = await import('../../api/cdr-search/client')
const api = apiModule as unknown as MockedApi
const { default: MergeAnalysis, parseList } = await import('../../pages/cdr-search/MergeAnalysis')

const N1 = '919810000001'; const N2 = '919810000002'; const N3 = '919810000003'; const IMEI1 = '356938035643809'; const IMEI2 = '490154203237518'
const T = '2026-10-01T04:00:00Z'
const id = (type: string, value: string, extra = {}) => ({ type, value, in_group: true, record_count: 2, first_observed: T, last_observed: T, supporting_record_ids: ['R1'], ...extra })

const RESULT = {
  case_id: 'C1', window: {}, group: { numbers: [N1, N2], imeis: [IMEI1], imsis: [] },
  totals: { records: 6, calls: 5, sms: 1, data: 0, total_duration_seconds: 300, numbers: 3, imeis: 2, imsis: 0, active_days: 1, first_record_at: T, last_record_at: T },
  identifiers: [id('number', N1), id('number', N2), id('number', N3, { in_group: false }), id('imei', IMEI1), id('imei', IMEI2, { in_group: false })],
  cross_use: [{ number: N1, imei: IMEI1, imsi: null, record_count: 2, first_observed: T, last_observed: T, supporting_record_ids: ['R1'] }],
  switches: [{ at: T, changed: ['imei'], from: { number: N2, imei: IMEI1, imsi: null }, to: { number: N2, imei: IMEI2, imsi: null }, record_ids: ['R3', 'R4'] }],
  switches_truncated: false,
  suggested_additions: [
    { ...id('number', N3, { in_group: false }), recorded_together_with: [IMEI1] },
    { ...id('imei', IMEI2, { in_group: false }), recorded_together_with: [N1, N2] },
  ],
  daily: [{ date: '2026-10-01', total: 6, by_number: { [N1]: 3 } }],
  contacts: [{ contact_number: '919820000001', total_count: 2, shared_by_numbers: 2, per_number: { [N1]: 1, [N2]: 1 }, first_observed: T, last_observed: T, supporting_record_ids: ['R1'] }],
  internal_contacts: [{ numbers: [N1, N2], record_count: 1, first_observed: T, last_observed: T, supporting_record_ids: ['R6'] }],
  towers: [{ tower_id: 'TWR1', lac: '10', record_count: 5, numbers: [N1, N2], first_observed: T, last_observed: T, supporting_record_ids: ['R1'] }],
  notes: ['Identifiers are grouped because the ANALYST put them in the group. A shared IMEI is an observed association, not proof.'],
}

beforeEach(() => {
  vi.clearAllMocks()
  api.cases.mockResolvedValue({ items: [{ case_id: 'C1', record_count: 10 }] })
  api.topContacts.mockResolvedValue({ contacts: [] })
})

describe('parseList', () => {
  it('splits on commas, spaces and new lines and drops duplicates and blanks', () => {
    expect(parseList('a, b\nc  a;; d')).toEqual(['a', 'b', 'c', 'd'])
    expect(parseList('')).toEqual([])
    expect(parseList(undefined)).toEqual([])
  })
})

describe('Merge Analysis page', () => {
  it('asks for an identifier first and does not call the API with an empty group', async () => {
    renderWithProviders(<MergeAnalysis />)
    expect(await screen.findByText(/Enter at least one number, IMEI or IMSI/)).toBeInTheDocument()
    expect(screen.getByText(/Copy the page address to share this analysis/)).toBeInTheDocument()
    expect(screen.queryByText(/kept in the address/)).toBeNull()
    expect(api.merge).not.toHaveBeenCalled()
  })

  it('sends the group as lists and shows every section of the result', async () => {
    api.merge.mockResolvedValue(RESULT)
    renderWithProviders(<MergeAnalysis />)
    await userEvent.type(await screen.findByLabelText('Phone numbers'), `${N1}, ${N2}`)
    await userEvent.type(screen.getByLabelText('IMEIs'), IMEI1)
    await userEvent.click(screen.getByRole('button', { name: /Merge and analyse/ }))
    await waitFor(() => expect(api.merge).toHaveBeenCalled())
    const sent = api.merge.mock.calls.at(-1)![0]
    expect(sent.numbers).toEqual([N1, N2]); expect(sent.imeis).toEqual([IMEI1]); expect(sent.imsis).toEqual([])
    expect(await screen.findByText('Combined activity')).toBeInTheDocument()
    expect(screen.getByText(/Switches between numbers, handsets and SIMs \(1\)/)).toBeInTheDocument()
    expect(screen.getByText('Suggested additions (2)')).toBeInTheDocument()
    expect(screen.getByText(/Contacts of the group \(1\)/)).toBeInTheDocument()
    expect(screen.getByText(/Communication between the group's own numbers \(1\)/)).toBeInTheDocument()
    expect(screen.getByText(/Towers used by the group \(1\)/)).toBeInTheDocument()
    expect(screen.getAllByText(/not proof/).length).toBeGreaterThan(0)  // the caveat is always shown
    expect(screen.getAllByText('Recorded with the group').length).toBe(2)  // N3 and IMEI2 are not in the group
  })

  it('adds a suggested identifier to the group and analyses again', async () => {
    api.merge.mockResolvedValue(RESULT)
    renderWithProviders(<MergeAnalysis />)
    await userEvent.type(await screen.findByLabelText('Phone numbers'), N1)
    await userEvent.click(screen.getByRole('button', { name: /Merge and analyse/ }))
    await screen.findByText('Suggested additions (2)')
    const buttons = screen.getAllByRole('button', { name: /Add to group/ })
    await userEvent.click(buttons[0])  // N3 (a number)
    await waitFor(() => expect(api.merge.mock.calls.at(-1)![0].numbers).toEqual([N1, N3]))
    expect(screen.getByLabelText('Phone numbers')).toHaveValue(`${N1}, ${N3}`)
    await userEvent.click(screen.getAllByRole('button', { name: /Add to group/ })[1])  // IMEI2 (an IMEI)
    await waitFor(() => expect(api.merge.mock.calls.at(-1)![0].imeis).toEqual([IMEI2]))
  })

  it('suggests the most active numbers with their record counts and adds a picked one', async () => {
    api.topContacts.mockResolvedValue({ contacts: [{ contact_number: N1, total_count: 42 }, { contact_number: N2, total_count: 7 }] })
    renderWithProviders(<MergeAnalysis />)
    const pick = await screen.findByRole('button', { name: new RegExp(`Add ${N1}`) })
    expect(pick).toHaveTextContent('42')
    await userEvent.click(pick)
    expect(screen.getByLabelText('Phone numbers')).toHaveValue(N1)
    expect(screen.queryByRole('button', { name: new RegExp(`Add ${N1}`) })).toBeNull() // already in the group
    await userEvent.type(screen.getByLabelText('Phone numbers'), `, 919800000099`)       // typing still works
    expect(screen.getByLabelText('Phone numbers')).toHaveValue(`${N1}, 919800000099`)
  })

  it('shows the server message when the group is refused', async () => {
    api.merge.mockRejectedValue({ response: { status: 422, data: { detail: 'The number 123 has no canonical in-msisdn.v1 number.' } } })
    renderWithProviders(<MergeAnalysis />)
    await userEvent.type(await screen.findByLabelText('Phone numbers'), '123')
    await userEvent.click(screen.getByRole('button', { name: /Merge and analyse/ }))
    expect(await screen.findByText(/no canonical in-msisdn.v1 number/)).toBeInTheDocument()
  })
})
