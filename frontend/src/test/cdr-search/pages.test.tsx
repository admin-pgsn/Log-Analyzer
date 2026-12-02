import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { RECORD, renderWithProviders, searchResponse, type MockedApi } from './utils'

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
const { default: Search } = await import('../../pages/cdr-search/Search')
const { default: Dashboard } = await import('../../pages/cdr-search/Dashboard')
const { default: Anomalies, methodText, thresholdText, lastYear } = await import('../../pages/cdr-search/Anomalies')
const { default: CommonContacts } = await import('../../pages/cdr-search/CommonContacts')
const { default: RecordsTable } = await import('../../components/cdr-search/RecordsTable')

const FINDING = {
  finding_id: 'f1', anomaly_type: 'call_burst', severity: 'medium', title: 'Burst of 6 records for 9000000001',
  description: '6 records within 7 minutes.', detection_reason: 'At least 5 records in 10 minutes.',
  entity: { type: 'number', value: '9000000001' }, observation_start: '2026-10-01T09:00:00+05:45',
  observation_end: '2026-10-01T09:07:00+05:45', supporting_record_ids: ['CDR001', 'CDR002'], supporting_record_count: 2,
  detection_method: 'rule:sliding_time_window_count', thresholds: { min_records: 5 }, confidence: 'low',
  evidence_quality: 'Based on 2 supporting record(s).',
}

beforeEach(() => {
  vi.clearAllMocks()
  localStorage.clear()
  api.cases.mockResolvedValue({ items: [{ case_id: 'CASE001', record_count: 10 }] })
  api.filterOptions.mockResolvedValue({ call_type: ['OUTGOING'], network_type: ['4G'], operator: ['Sample Telecom'], lac: ['101'] })
  api.geoStatus.mockResolvedValue({ available: false, reason: 'Geographic filtering is not available.' })
  api.search.mockResolvedValue(searchResponse([RECORD]))
})

describe('RecordsTable', () => {
  it('renders records, marks missing end time and reports sort clicks', async () => {
    const onSort = vi.fn()
    render(<RecordsTable rows={[RECORD]} sortBy="start_timestamp" sortOrder="desc" onSort={onSort} />)
    expect(screen.queryByText('CDR001')).not.toBeInTheDocument() // the long record id is not a column (it is in the details)
    expect(screen.queryByRole('columnheader', { name: /Record ID/ })).toBeNull()
    expect(screen.getByText('n/a')).toBeInTheDocument()          // end timestamp not invented
    expect(screen.getByText('4m 0s')).toBeInTheDocument()
    await userEvent.click(screen.getByRole('button', { name: /Duration/ }))
    expect(onSort).toHaveBeenCalledWith('duration_seconds')
  })
})

describe('Advanced Search page', () => {
  it('sends combined filters to the API and resets them', async () => {
    renderWithProviders(<Search />)
    await waitFor(() => expect(api.search).toHaveBeenCalled())
    expect(api.search.mock.calls[0][0]).toMatchObject({ case_id: 'CASE001', page: 1, sort_by: 'start_timestamp' })

    await userEvent.type(screen.getByLabelText('Phone number'), '0002')
    await userEvent.click(screen.getByText('More filters'))
    await userEvent.selectOptions(screen.getByLabelText(/Direction/), 'incoming')
    await userEvent.click(screen.getByRole('button', { name: /^Search$/ }))
    await waitFor(() => expect(api.search).toHaveBeenLastCalledWith(
      expect.objectContaining({ case_id: 'CASE001', number: '0002', direction: 'incoming' })))
    expect(screen.getByText('Number: 0002')).toBeInTheDocument()

    await userEvent.click(screen.getByRole('button', { name: /Reset/ }))
    await waitFor(() => expect(api.search.mock.lastCall![0].number).toBe(''))
    expect(screen.getByLabelText('Phone number')).toHaveValue('')
  })

  it('shows the empty state and no developer wording about the geographic filter', async () => {
    api.search.mockResolvedValue(searchResponse([], 0))
    renderWithProviders(<Search />)
    expect(await screen.findByText('No matching records')).toBeInTheDocument()
    expect(screen.queryByText(/Geographic filtering is not available/)).toBeNull()
    expect(screen.queryByText(/Unavailable here/)).toBeNull()
    expect(document.body.textContent).not.toMatch(/GEO_API_BASE_URL|Developer 3/)
  })

  it('offers one plain link to the area search on the map', async () => {
    renderWithProviders(<Search />)
    const link = await screen.findByTestId('geo-search-link')
    expect(link).toHaveAttribute('href', 'http://127.0.0.1:55483/cases/CASE001/geo-search')
    expect(link).toHaveTextContent('Search by area on the map')
  })

  it('keeps phone number, party and time range visible and the rest under More filters', async () => {
    renderWithProviders(<Search />)
    await screen.findByLabelText('Phone number')
    const more = screen.getByText('More filters').closest('details') as HTMLDetailsElement
    expect(more.open).toBe(false)
    for (const label of [/^Phone number/, /^Party/, /^From/, /^To/]) expect(more.contains(screen.getByLabelText(label))).toBe(false)
    const inside: Array<string | RegExp> = ['IMEI', 'IMSI', 'Cell tower (Cell ID)', 'LAC', 'Network type', 'Operator', 'Call type', 'Category', /^Direction/]
    for (const label of inside) {
      expect(more.contains(screen.getByLabelText(label))).toBe(true)
    }
    await userEvent.type(screen.getByLabelText('IMEI'), '3569')
    expect(more.querySelector('summary .count-badge')).toHaveTextContent('1')
  })

  it('shows the direction once per row', async () => {
    api.search.mockResolvedValue(searchResponse([RECORD]))
    renderWithProviders(<Search />)
    await screen.findByText('4m 0s')
    expect(within(screen.getByRole('table')).getAllByText(/^Outgoing$/)).toHaveLength(1)
  })

  it('suggests the most active numbers of the case and still accepts typing', async () => {
    api.topContacts.mockResolvedValue({ contacts: [
      { contact_number: '9000000001', total_count: 42 }, { contact_number: '9000000002', total_count: 7 }] })
    renderWithProviders(<Search />)
    const input = await screen.findByLabelText('Phone number')
    await waitFor(() => expect(input.getAttribute('list')).toBeTruthy())
    const options = [...(document.getElementById(input.getAttribute('list') as string) as HTMLElement).querySelectorAll('option')]
    expect(options.map((o) => o.value)).toEqual(['9000000001', '9000000002'])
    expect(options[0].getAttribute('label')).toBe('9000000001 · 42 records')
    expect(api.topContacts).toHaveBeenCalledWith(expect.objectContaining({ case_id: 'CASE001' }))
    await userEvent.type(input, '9123')
    expect(input).toHaveValue('9123')
  })

  it('shows API errors', async () => {
    api.search.mockRejectedValue({ response: { status: 422, data: { detail: 'Invalid date range' } } })
    renderWithProviders(<Search />)
    expect(await screen.findByRole('alert')).toHaveTextContent('Invalid date range')
  })
})

describe('Dashboard', () => {
  it('renders statistics from the API', async () => {
    api.summary.mockResolvedValue({ summary: { total_records: 10, unique_numbers: 5, unique_imeis: 5, unique_imsis: 5,
      outgoing_records: 6, incoming_records: 4, unknown_direction_records: 0, total_duration_seconds: 1620,
      first_record_at: '2026-10-01T09:00:00+05:45', last_record_at: '2026-10-01T13:30:00+05:45' } })
    api.frequency.mockResolvedValue({ daily: [{ period: '2026-10-01', total: 10, incoming: 4, outgoing: 6, unknown_direction: 0 }] })
    api.topContacts.mockResolvedValue({ contacts: [{ contact_number: '9000000001', total_count: 9, outgoing_count: 9,
      incoming_count: 0, supporting_record_ids: ['CDR001'] }] })
    api.anomalies.mockResolvedValue({ findings: [FINDING] })
    renderWithProviders(<Dashboard />)
    const total = await screen.findByText('Total CDR records')
    expect(within(total.parentElement as HTMLElement).getByText('10')).toBeInTheDocument()
    expect(await screen.findByText(FINDING.title)).toBeInTheDocument()
    expect(api.summary).toHaveBeenCalledWith({ case_id: 'CASE001' })
  })
})

describe('Communication Anomalies', () => {
  it('shows explainable findings, insufficient data and opens supporting records', async () => {
    api.anomalies.mockResolvedValue({
      records_evaluated: 10, findings: [FINDING], disclaimer: 'These indicators do not establish wrongdoing.',
      insufficient_data: [{ rule: 'bulk_sms', reason: 'No SMS records in the selected scope.' }],
      rules_evaluated: [{ rule: 'call_burst', status: 'evaluated', findings: 1 }, { rule: 'bulk_sms', status: 'insufficient_data', findings: 0 }],
      thresholds: { burst_min_records: 5 },
    })
    renderWithProviders(<Anomalies />)
    expect(await screen.findByText(FINDING.title)).toBeInTheDocument()
    expect(screen.getByText('At least 5 records in 10 minutes.')).toBeInTheDocument()
    expect(screen.getByText(/No SMS records/)).toBeInTheDocument()
    expect(screen.getByText(/do not establish wrongdoing/)).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: /2 records/ }))
    await waitFor(() => expect(api.search).toHaveBeenLastCalledWith(
      expect.objectContaining({ case_id: 'CASE001', record_ids: 'CDR001,CDR002' })))
    expect(await screen.findByRole('dialog')).toBeInTheDocument()
  })
})

describe('Common Contacts', () => {
  it('sends the selected numbers and renders the comparison', async () => {
    api.commonContacts.mockResolvedValue({
      numbers: ['9000000002', '9000000003'], min_shared: 2, subscriber_totals: { 9000000002: 4, 9000000003: 3 },
      direct_links_between_selected: [], notes: [],
      common_contacts: [{ contact_number: '9000000001', shared_by: 2, total_count: 5, per_subscriber: {
        9000000002: { count: 3, incoming: 3, outgoing: 0, unknown_direction: 0, record_ids: ['CDR001'] },
        9000000003: { count: 2, incoming: 2, outgoing: 0, unknown_direction: 0, record_ids: ['CDR003'] } } }],
    })
    renderWithProviders(<CommonContacts />)
    await userEvent.type(await screen.findByLabelText('Subscriber 1'), '9000000002')
    await userEvent.type(screen.getByLabelText('Subscriber 2'), '9000000003')
    await userEvent.click(screen.getByRole('button', { name: /Compare/ }))
    await waitFor(() => expect(api.commonContacts).toHaveBeenCalledWith(
      expect.objectContaining({ case_id: 'CASE001', numbers: ['9000000002', '9000000003'] })))
    expect(await screen.findByText('Common contacts (1)')).toBeInTheDocument()
  })
})

describe('Communication Anomalies (clean-up)', () => {
  const rules = [{ rule: 'call_burst', status: 'evaluated', findings: 1 }, { rule: 'bulk_sms', status: 'insufficient_data', findings: 0 }]
  const base = { records_evaluated: 10, rules_evaluated: rules, insufficient_data: [{ rule: 'bulk_sms', reason: 'No SMS records in the selected scope.' }],
    thresholds: { burst_min_records: 5, burst_window_minutes: 10, high_freq_pair_daily: 20, bulk_sms_min_messages: 50, bulk_sms_min_recipients: 20, change_ratio: 3 },
    disclaimer: 'These indicators do not establish wrongdoing.' }
  const dq = (id: string, severity: string, extra = {}) => ({ ...FINDING, finding_id: id, severity, anomaly_type: 'data_quality', title: `Finding ${id}`,
    entity: { type: 'dataset', value: 'CASE001' }, detection_method: 'rule:field_validation:invalid_imei_format',
    thresholds: { check: 'invalid_imei_format' }, ...extra })

  it('turns method and thresholds into words', () => {
    expect(methodText('rule:field_validation:invalid_imei_format')).toBe('Rule: field validation – invalid imei format')
    expect(thresholdText({ min_records: 5, check: 'invalid_imei_format' })).toBe('min records: 5, check: invalid imei format')
    expect(thresholdText({})).toBe('–')
  })

  it('starts on the last 12 months', () => {
    expect(lastYear(new Date(2026, 10, 18))).toEqual({ start_date: '2025-11-18', end_date: '2026-11-18' })
  })

  it('shows one summary line, findings by severity first, the reasoning folded and the rule table folded', async () => {
    api.anomalies.mockResolvedValue({ ...base, findings: [dq('a', 'low'), dq('b', 'high'), dq('c', 'medium')] })
    const { container } = renderWithProviders(<Anomalies />)
    await screen.findByText('Finding a')
    expect(container.querySelector('[data-section="anomaly-summary"]')?.textContent).toMatch(/3 indicators · 1 high · 1 medium · 1 low · 10 records checked · 1 of 2 rules ran \(1 need more data\)/)
    expect([...container.querySelectorAll('.finding-head strong')].map((n) => n.textContent)).toEqual(['Finding b', 'Finding c', 'Finding a'])
    const first = container.querySelector('.finding') as HTMLElement
    expect(within(first).queryByText('Subject')).toBeNull()               // a whole-case finding has no subject line
    expect((first.querySelector('details.why') as HTMLDetailsElement).open).toBe(false)
    expect(within(first.querySelector('details.why') as HTMLElement).getByText('Rule: field validation – invalid imei format')).toBeInTheDocument()
    expect(container.textContent).not.toMatch(/rule:field_validation|check=invalid/)
    const how = container.querySelector('details[data-section="how-checked"]') as HTMLDetailsElement
    expect(how.open).toBe(false)
    expect(within(how).getByText(/No SMS records in the selected scope/)).toBeInTheDocument()
    expect(container.querySelectorAll('.anomaly-filters')).toHaveLength(0) // three findings or fewer: no filter row
  })

  it('keeps number and period visible, the thresholds folded, and filters only for longer lists', async () => {
    api.anomalies.mockResolvedValue({ ...base, findings: [dq('a', 'low'), dq('b', 'high'), dq('c', 'medium'), dq('d', 'medium', { anomaly_type: 'call_burst', entity: { type: 'number', value: '9000000001' } })] })
    const { container } = renderWithProviders(<Anomalies />)
    await screen.findByText('Finding a')
    const th = container.querySelector('details[data-section="thresholds"]') as HTMLDetailsElement
    expect(th.open).toBe(false)
    expect(th.contains(screen.getByLabelText(/^Call burst – records/))).toBe(true)
    expect(th.contains(screen.getByLabelText(/^Number/))).toBe(false)
    expect((screen.getByLabelText(/From/) as HTMLInputElement).value).toMatch(/^\d{4}-\d{2}-\d{2}$/)
    expect(api.anomalies.mock.calls[0][0]).toMatchObject({ case_id: 'CASE001' })
    expect(api.anomalies.mock.calls[0][0].start_date).toMatch(/^\d{4}-\d{2}-\d{2}$/)
    expect(container.querySelectorAll('.anomaly-filters')).toHaveLength(1)
    await userEvent.selectOptions(screen.getByLabelText('Severity'), 'high')
    expect([...container.querySelectorAll('.finding-head strong')].map((n) => n.textContent)).toEqual(['Finding b'])
    // a finding about a number keeps its subject line
    await userEvent.selectOptions(screen.getByLabelText('Severity'), 'medium')
    expect(screen.getByText('9000000001')).toBeInTheDocument()
  })
})
