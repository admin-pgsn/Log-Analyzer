import { render, screen } from '@testing-library/react'
import { describe, expect, it } from 'vitest'
import { KpiCard, ShareBar } from '../../components/cdr-search/Common'
import RecordsTable from '../../components/cdr-search/RecordsTable'
import { durationBuckets, volumeTiles } from '../../pages/cdr-search/Frequency'
import { RECORD } from './utils'

describe('Search & Analytics redesign helpers', () => {
  it('buckets call durations, ignoring records without a duration', () => {
    const items = [{ duration_seconds: 10 }, { duration_seconds: 30 }, { duration_seconds: 59 }, { duration_seconds: 61 },
      { duration_seconds: 299 }, { duration_seconds: 5000 }, { duration_seconds: null }, {}]
    const counts = Object.fromEntries(durationBuckets(items).map((b) => [b.label, b.records]))
    expect(counts).toEqual({ '0-30 s': 1, '30-60 s': 2, '1-2 min': 1, '2-5 min': 1, '5-10 min': 0, '10+ min': 1 })
  })

  it('shows a percentage share, and a dash when there is no total', () => {
    const { rerender } = render(<ShareBar value={1} total={4} />)
    expect(screen.getByText('25.0%')).toBeInTheDocument()
    rerender(<ShareBar value={1} total={0} />)
    expect(screen.getByText('—')).toBeInTheDocument()
  })

  it('renders a KPI card whose label and value share a parent', () => {
    render(<KpiCard label="Active towers" value={9} hint="distinct cell towers" />)
    const label = screen.getByText('Active towers')
    expect(label.parentElement).toHaveTextContent('9')
  })

  it('shows the evidence reference (source file and row) of a record', () => {
    render(<RecordsTable rows={[{ ...RECORD, source_file: 'calls.csv', source_row_number: 7 }]} sortBy="start_timestamp" sortOrder="desc" />)
    expect(screen.getByText('Evidence ref')).toBeInTheDocument()
    expect(screen.getByText('calls.csv · row 7')).toBeInTheDocument()
    expect(screen.getByText('Tower (Cell ID)')).toBeInTheDocument()
  })
})

describe('Frequency volume tiles', () => {
  it('add up to the total, with the unclassified records named', () => {
    const tiles = volumeTiles({ total_records: 50, outgoing_calls: 0, incoming_calls: 0, calls_unknown_direction: 0, call_records: 0,
      outgoing_sms: 0, incoming_sms: 0, sms_unknown_direction: 0, data_records: 0, unclassified_records: 50 })
    const v = Object.fromEntries(tiles.map((x) => [x.label, x.value]))
    expect(v['Total records']).toBe(50)
    expect(v.Unclassified).toBe(50)
    expect(v.Calls + v.SMS + v['Data records'] + v.Unclassified).toBe(v['Total records'])
  })

  it('works out the unclassified records itself when the API does not send them, and hides the tile at zero', () => {
    const t = { total_records: 10, outgoing_calls: 4, incoming_calls: 2, calls_unknown_direction: 1, outgoing_sms: 1, incoming_sms: 0, sms_unknown_direction: 1, data_records: 1 }
    const v = Object.fromEntries(volumeTiles(t).map((x) => [x.label, x.value]))
    expect(v).toMatchObject({ Calls: 7, SMS: 2, 'Data records': 1 })
    expect(v).not.toHaveProperty('Unclassified')
  })
})
