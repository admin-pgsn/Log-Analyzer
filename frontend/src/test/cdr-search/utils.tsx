import type { ReactElement } from 'react'
import type { Mock } from 'vitest'
import { render } from '@testing-library/react'
import { MemoryRouter } from 'react-router'
import type { api } from '../../api/cdr-search/client'
import { CaseProvider } from '../../state/cdr-search/CaseContext'
import { EvidenceProvider } from '../../state/cdr-search/EvidenceContext'
import type { CdrRecord, SearchResponse } from '../../types/cdr-search/types'

/** The API object as the tests see it after `vi.mock('../../api/cdr-search/client')`: every call is a mock function. */
export type MockedApi = Record<keyof typeof api, Mock>

export function renderWithProviders(ui: ReactElement) {
  return render(
    <MemoryRouter>
      <CaseProvider>
        <EvidenceProvider>{ui}</EvidenceProvider>
      </CaseProvider>
    </MemoryRouter>,
  )
}

export const RECORD: CdrRecord = {
  record_id: 'CDR001', case_id: 'CASE001', import_id: 'IMP', a_party: '9000000001', b_party: '9000000002',
  a_party_canonical: '9779000000001', b_party_canonical: '9779000000002', msisdn_rule_version: 'np-msisdn.v1',
  start_timestamp: '2026-10-01T09:00:00+05:45', end_timestamp: null, duration_seconds: 240, call_type: 'OUTGOING',
  direction: 'OUT', comm_category: 'CALL', originator: null, recipient: null, imei: 'IMEI001', imsi: 'IMSI001', cell_id: 'TWR001', lac: '101',
  network_type: '4G', source_operator: 'Sample Telecom', source_file: null, source_file_id: null, source_row_number: null, source_record_ref: null,
}

export function searchResponse(items: CdrRecord[], total = items.length): SearchResponse & { records: CdrRecord[] } {
  return {
    case_id: 'CASE001', items, total, page: 1, page_size: 25, total_pages: Math.ceil(total / 25),
    sort_by: 'start_timestamp', sort_order: 'desc', applied_filters: {}, records: items,
  }
}
