import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter } from 'react-router'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { RECORD, searchResponse, type MockedApi } from './utils'

vi.mock('../../api/cdr-search/client', async (orig) => {
  const actual = await orig<typeof import('../../api/cdr-search/client')>()
  const fn = () => vi.fn()
  return {
    ...actual,
    api: {
      health: fn(), cases: fn(), filterOptions: fn(), geoStatus: fn(), search: fn(), record: fn(), exportCsv: fn(),
      summary: fn(), graph: fn(), links: fn(), frequency: fn(), topContacts: fn(), commonContacts: fn(),
      behaviour: fn(), deviceAssociations: fn(), anomalies: fn(), auditEvents: fn(),
    },
  }
})

const { api: apiModule } = await import('../../api/cdr-search/client')
const api = apiModule as unknown as MockedApi
const { default: App } = await import('../../app/cdr-search/App')
const { NAV } = await import('../../components/cdr-search/Layout')

const FREQUENCY = {
  totals: { total_records: 3, outgoing_calls: 2, incoming_calls: 1, outgoing_sms: 0, incoming_sms: 0, sms_unknown_direction: 0, data_records: 0 },
  duration: { total_call_duration_seconds: 180, average_call_duration_seconds: 60, median_call_duration_seconds: 60, max_call_duration_seconds: 90, calls_missing_duration: 0, basis: 'basis' },
  peaks: { peak_hours: { values: ['10'], count: 2 }, peak_days: null, peak_weekdays: null, weekday_distribution: [] },
  daily: [], weekly: [], monthly: [], hourly: [], notes: [],
}
const BEHAVIOUR = {
  totals: { total_records: 3, active_days: 2, unique_contacts: 2, first_record_at: '2026-06-01T04:30:00Z', last_record_at: '2026-06-02T04:30:00Z' },
  data_sufficiency: { message: 'Enough data.' }, day_night_definition: { description: 'Day 06-22.' },
  day_vs_night: { day: 2, night: 1, night_record_ids: ['r1'] }, weekday_vs_weekend: { weekday: 3, weekend: 0, weekend_record_ids: [] },
  direction_distribution: { outgoing: 2, incoming: 1, unknown: 0 }, findings: [{ finding: 'Most records are in the day.' }],
  hourly: [], weekday_distribution: [], daily: [], period: 'week', period_comparison: [], call_type_distribution: [],
}

function renderAt(path: string) {
  return render(<MemoryRouter initialEntries={[path]}><App /></MemoryRouter>)
}

beforeEach(() => {
  vi.clearAllMocks()
  localStorage.clear()
  api.health.mockResolvedValue({ auth_mode: 'development' })
  api.cases.mockResolvedValue({ items: [{ case_id: 'CASE001', record_count: 10 }] })
  api.filterOptions.mockResolvedValue({ call_type: [], network_type: [], operator: [], lac: [] })
  api.geoStatus.mockResolvedValue({ available: false, reason: 'Geographic filtering is not available.' })
  api.search.mockResolvedValue(searchResponse([RECORD]))
  api.graph.mockResolvedValue({ focus_number: null, nodes: [], edges: [], identity_note: '', direction_note: '' })
  api.topContacts.mockResolvedValue({ mode: 'most_active', contacts: [] })
  api.summary.mockResolvedValue({ summary: { total_records: 0 } })
  api.anomalies.mockResolvedValue({ findings: [] })
  api.frequency.mockResolvedValue(FREQUENCY)
  api.behaviour.mockResolvedValue(BEHAVIOUR)
  api.links.mockResolvedValue({ entities: [], direct_relationships: [], inferred_relationships: [], notes: [], start_entity: { id: 'imei:1' } })
})

describe('retired pages redirect to the one canonical page', () => {
  it.each([
    ['/records', 'Advanced Search'],
    ['/links', 'Call Graph'],
    ['/behaviour', 'Frequency & Behaviour'],
    ['/top-contacts', 'Contacts'],
    ['/common-contacts', 'Contacts'],
  ])('%s opens %s', async (path, heading) => {
    renderAt(path)
    expect(await screen.findByRole('heading', { level: 1, name: heading })).toBeTruthy()
  })
})

describe('navigation lists each feature once', () => {
  it('has no CDR Records, Link Analysis or Behaviour Profile entry and no duplicate target', () => {
    const labels = NAV.map((n) => n.label)
    for (const retired of ['CDR Records', 'Link Analysis', 'Behaviour Profile']) expect(labels).not.toContain(retired)
    expect(labels).toContain('Frequency & Behaviour')
    expect(labels).toContain('Contacts')
    expect(labels).not.toContain('Top Contacts')
    expect(labels).not.toContain('Common Contacts')
    expect(new Set(NAV.map((n) => n.to)).size).toBe(NAV.length)
    expect(new Set(labels).size).toBe(labels.length)
  })
})

describe('Advanced Search is the only record browser', () => {
  it('lists every record of the case without a filter', async () => {
    renderAt('/search')
    await waitFor(() => expect(api.search).toHaveBeenCalled())
    expect(api.search.mock.calls[0][0].number || '').toBe('')
    expect((await screen.findAllByText('4m 0s')).length).toBeGreaterThan(0)
    expect(screen.getByRole('button', { name: /Export CSV/ })).toBeTruthy()
  })
})

describe('Call Graph carries the link analysis', () => {
  it('asks for IMEI associations of an IMEI target and keeps the phone-number graph out of it', async () => {
    renderAt('/graph')
    await screen.findByRole('heading', { level: 1, name: 'Call Graph' })
    const user = userEvent.setup()
    await user.selectOptions(await screen.findByLabelText(/Target type/), 'imei')
    await user.type(screen.getByLabelText(/Target number, IMEI or IMSI/), '356938035643809')
    await user.click(screen.getByRole('button', { name: /Build graph/ }))
    await waitFor(() => expect(api.links).toHaveBeenCalled())
    expect(api.links.mock.calls.at(-1)![0]).toMatchObject({ entity: '356938035643809', entity_type: 'imei', max_depth: '2' })
    expect(await screen.findByText(/Associations of IMEI/)).toBeTruthy()
    expect(screen.getByText(/Inferred multi-hop associations/)).toBeTruthy()
    expect(api.graph.mock.calls.every((c) => !c[0].number)).toBe(true) // no phone-number graph is requested for an IMEI target
  })
})

describe('Frequency & Behaviour carries the behaviour profile', () => {
  it('adds day/night, weekday/weekend, unique contacts and findings for a number', async () => {
    renderAt('/frequency')
    await screen.findByRole('heading', { level: 1, name: 'Frequency & Behaviour' })
    const user = userEvent.setup()
    await user.type(await screen.findByLabelText(/^Number/), '9000000001')
    await user.click(screen.getByRole('button', { name: /Analyse/ }))
    await waitFor(() => expect(api.behaviour).toHaveBeenCalled())
    expect(api.behaviour.mock.calls.at(-1)![0]).toMatchObject({ number: '9000000001', day_start_hour: '6', night_start_hour: '22', period: 'week' })
    for (const text of ['Day vs night', 'Weekday vs weekend', 'Unique contacts', 'Most records are in the day.']) {
      expect((await screen.findAllByText(text)).length).toBeGreaterThan(0)
    }
    expect(api.frequency.mock.calls.at(-1)![0]).not.toHaveProperty('day_start_hour') // behaviour settings are not frequency filters
  })
})

describe('Contacts: top and common contacts on one page', () => {
  it('shows both analyses as sections of one page', async () => {
    renderAt('/contacts')
    await screen.findByRole('heading', { level: 1, name: 'Contacts' })
    expect(screen.getByRole('heading', { level: 2, name: 'Most frequent contacts' })).toBeTruthy()
    expect(screen.getByRole('heading', { level: 2, name: 'Common contacts' })).toBeTruthy()
    // The sections show their forms once the case list has loaded (asynchronously), so wait for them.
    expect(await screen.findByRole('button', { name: /Analyse/ })).toBeTruthy()
    expect(await screen.findByRole('button', { name: /Compare/ })).toBeTruthy()
    // the number pickers use the existing most-active-numbers call
    await waitFor(() => expect(api.topContacts).toHaveBeenCalledWith(expect.objectContaining({ case_id: 'CASE001' })))
  })
})

describe('the development authorisation notice', () => {
  it('is not shown on the Analytics dashboard (removed at the owner request)', async () => {
    renderAt('/')
    await screen.findByRole('heading', { level: 1, name: 'Dashboard' })
    await waitFor(() => expect(api.health).toHaveBeenCalled())
    expect(screen.queryByText(/Development authorisation mode/)).toBeNull()
  })
})

describe('Call Graph opens on the most active number', () => {
  const G = (focus: string | null) => ({ focus_number: focus, nodes: [], edges: [], identity_note: '', direction_note: '' })

  it('asks for one hop of the busiest number instead of drawing the whole case', async () => {
    api.topContacts.mockResolvedValue({ mode: 'most_active', contacts: [{ contact_number: '919000000001', total_count: 9 }, { contact_number: '919000000002', total_count: 4 }] })
    api.graph.mockResolvedValue(G('919000000001'))
    renderAt('/graph')
    await waitFor(() => expect(api.graph).toHaveBeenCalled())
    expect(api.graph.mock.calls[0][0]).toMatchObject({ case_id: 'CASE001', number: '919000000001', depth: '1' })
    expect(api.graph.mock.calls.every((c) => c[0].number)).toBe(true)  // never the whole case first
    expect(await screen.findByLabelText(/Target number, IMEI or IMSI/)).toHaveValue('919000000001')
    // the whole case is one click away
    await userEvent.click(screen.getByRole('button', { name: /Show whole case/ }))
    await waitFor(() => expect(api.graph.mock.lastCall![0].number).toBe(''))
  })

  it('shows the whole case when the case has no numbers to suggest, with only the main options visible', async () => {
    api.graph.mockResolvedValue(G(null))
    renderAt('/graph')
    await waitFor(() => expect(api.graph).toHaveBeenCalled())
    expect(api.graph.mock.calls[0][0].number || '').toBe('')
    const more = screen.getByText('More options').closest('details') as HTMLDetailsElement
    expect(more.open).toBe(false)
    for (const label of [/^Target type/, /^Target number/, /^From \(/, /^To \(/]) expect(more.contains(screen.getByLabelText(label))).toBe(false)
    for (const label of [/^Graph depth/, /^Call type/, /^Min\. records/, /^Link filter/, /Show IMEI and IMSI/]) expect(more.contains(screen.getByLabelText(label))).toBe(true)
  })

  it('keeps the association depth with the associations, not in the graph form', async () => {
    api.graph.mockResolvedValue(G(null))
    renderAt('/graph')
    await screen.findByRole('heading', { level: 1, name: 'Call Graph' })
    const user = userEvent.setup()
    await user.type(await screen.findByLabelText(/Target number, IMEI or IMSI/), '9000000001')
    await user.click(screen.getByRole('button', { name: /Build graph/ }))
    const depth = await screen.findByLabelText('Association depth')
    expect(depth.closest('[data-section="associations"]')).toBeTruthy()
    await user.selectOptions(depth, '3')
    await waitFor(() => expect(api.links.mock.lastCall![0].max_depth).toBe('3'))
  })
})

describe('Frequency & Behaviour page', () => {
  const FULL = { ...FREQUENCY, totals: { ...FREQUENCY.totals, total_records: 6, call_records: 0, calls_unknown_direction: 0, unclassified_records: 6, outgoing_calls: 0, incoming_calls: 0 },
    daily: [{ period: '2026-06-01', total: 3, outgoing: 0, incoming: 0, unknown_direction: 3 }, { period: '2026-10-01', total: 3, outgoing: 1, incoming: 2, unknown_direction: 0 }],
    weekly: [{ period: '2026-05-25', total: 3, outgoing: 0, incoming: 0, unknown_direction: 3 }, { period: '2026-09-28', total: 3, outgoing: 1, incoming: 2, unknown_direction: 0 }],
    monthly: [{ period: '2026-06', total: 3, outgoing: 0, incoming: 0, unknown_direction: 3 }, { period: '2026-10', total: 3, outgoing: 1, incoming: 2, unknown_direction: 0 }] }

  it('shows one Trend chart with a Day / Week / Month switch instead of three charts', async () => {
    api.frequency.mockResolvedValue(FULL)
    renderAt('/frequency')
    await screen.findByRole('heading', { level: 2, name: 'Trend' })
    expect(screen.getByText('Only days with records are shown.')).toBeTruthy()
    expect(screen.queryByRole('heading', { level: 2, name: /Weekly trend|Monthly trend|Peak periods/ })).toBeNull()
    const day = screen.getByRole('button', { name: 'Day' })
    expect(day.getAttribute('aria-pressed')).toBe('true')
    await userEvent.click(screen.getByRole('button', { name: 'Month' }))
    expect(screen.getByRole('button', { name: 'Month' }).getAttribute('aria-pressed')).toBe('true')
    expect(screen.queryByText('Only days with records are shown.')).toBeNull()
  })

  it('names the unclassified records and shows the peaks as tiles', async () => {
    api.frequency.mockResolvedValue(FULL)
    renderAt('/frequency')
    expect(await screen.findByText('Unclassified')).toBeTruthy()
    for (const label of ['Total records', 'Calls', 'SMS', 'Data records', 'Peak day', 'Peak weekday']) expect(screen.getAllByText(label).length).toBeGreaterThan(0)
    expect(screen.queryByText('Calls without duration')).toBeNull()
  })

  it('keeps the behaviour settings away until a number is entered, and a suggested number analyses it', async () => {
    api.frequency.mockResolvedValue(FULL)
    api.topContacts.mockResolvedValue({ contacts: [{ contact_number: '9000000001', total_count: 12 }] })
    renderAt('/frequency')
    await screen.findByRole('heading', { level: 1, name: 'Frequency & Behaviour' })
    expect(screen.queryByLabelText(/Day starts at/)).toBeNull()
    const pick = await screen.findByRole('button', { name: /Add 9000000001/ })
    await userEvent.click(pick)
    await waitFor(() => expect(api.behaviour).toHaveBeenCalled())
    expect(api.frequency.mock.calls.at(-1)![0]).toMatchObject({ number: '9000000001' })
    expect(screen.getByLabelText(/^Number/)).toHaveValue('9000000001')
    expect(screen.getByText('Behaviour settings')).toBeTruthy()
  })
})
