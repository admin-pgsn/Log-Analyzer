import { screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { renderWithProviders, type MockedApi } from './utils'

vi.mock('../../api/cdr-search/client', async (orig) => {
  const actual = await orig<typeof import('../../api/cdr-search/client')>()
  return { ...actual, api: { report: vi.fn(), cases: vi.fn(), topContacts: vi.fn() } }
})

const { api: apiModule } = await import('../../api/cdr-search/client')
const api = apiModule as unknown as MockedApi
const { default: Report } = await import('../../pages/cdr-search/Report')

beforeEach(() => {
  vi.clearAllMocks()
  api.cases.mockResolvedValue({ items: [{ case_id: 'C1', record_count: 10 }] })
  globalThis.URL.createObjectURL = vi.fn(() => 'blob:x')
  globalThis.URL.revokeObjectURL = vi.fn()
})

describe('Analysis report page', () => {
  it('asks for the report in the chosen format and shows the file hash', async () => {
    api.report.mockResolvedValue({ blob: new Blob(['x'.repeat(10)]), sha256: 'ab'.repeat(32), filename: 'cdr_analysis_report_C1.xlsx' })
    renderWithProviders(<Report />)
    await userEvent.type(await screen.findByLabelText('Number'), '919810000001')
    await userEvent.selectOptions(screen.getByLabelText('Format'), 'xlsx')
    await userEvent.click(screen.getByRole('button', { name: /Create and download/ }))
    await waitFor(() => expect(api.report).toHaveBeenCalledWith(expect.objectContaining({ case_id: 'C1', number: '919810000001', format: 'xlsx' })))
    expect(await screen.findByText('Report created')).toBeInTheDocument()
    expect(screen.getByText('ab'.repeat(32))).toBeInTheDocument()
    expect(screen.getByText(/recorded in the audit trail of the case/)).toBeInTheDocument()
  })

  it('shows the server message when the report is refused', async () => {
    api.report.mockRejectedValue({ response: { status: 422, data: { detail: 'The number has no canonical in-msisdn.v1 number.' } } })
    renderWithProviders(<Report />)
    await userEvent.type(await screen.findByLabelText('Number'), '123')
    await userEvent.click(screen.getByRole('button', { name: /Create and download/ }))
    expect(await screen.findByRole('alert')).toHaveTextContent('no canonical')
    expect(screen.queryByText('Report created')).not.toBeInTheDocument()
  })

  it('starts on the last 12 months, offers the format in words and suggests the busiest numbers', async () => {
    api.topContacts.mockResolvedValue({ contacts: [{ contact_number: '919810000001', total_count: 12 }] })
    const { container } = renderWithProviders(<Report />)
    const input = await screen.findByLabelText('Number')
    expect((screen.getByLabelText(/From/) as HTMLInputElement).value).toMatch(/^\d{4}-\d{2}-\d{2}$/)
    expect(screen.getByRole('option', { name: 'PDF – to read or print' })).toBeInTheDocument()
    expect(screen.getByRole('option', { name: 'Excel – to analyse' })).toBeInTheDocument()
    await waitFor(() => expect(input.getAttribute('list')).toBeTruthy())
    expect((document.getElementById(input.getAttribute('list') as string) as HTMLElement).querySelector('option')?.getAttribute('label')).toBe('919810000001 · 12 records')
    expect(container.textContent).not.toMatch(/Download the communication analysis of the case \(or of one number\)/) // one-line description
    api.report.mockResolvedValue({ blob: new Blob(['x']), sha256: 'cd'.repeat(32), filename: 'r.pdf' })
    await userEvent.click(screen.getByRole('button', { name: /Create and download/ }))
    await waitFor(() => expect(api.report.mock.calls[0][0].start_date).toMatch(/^\d{4}-\d{2}-\d{2}$/))
  })

  it('says plainly that it is not a certified report', async () => {
    renderWithProviders(<Report />)
    expect(await screen.findByText(/not an official or certified forensic report/)).toBeInTheDocument()
  })
})
