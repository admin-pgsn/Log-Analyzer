import { afterEach, describe, expect, it, vi } from 'vitest'
import { http, loadProfile } from '../../api/cdr-search/client'
import { fmtDate, fmtDateTime, setDisplayProfile, tzLabel } from '../../lib/cdr-search/format'

const NEPAL = { display_timezone: 'Asia/Kathmandu', display_timezone_label: 'NPT' }
const INDIA = { display_timezone: 'Asia/Kolkata', display_timezone_label: 'IST' }

afterEach(() => {
  setDisplayProfile(NEPAL)
  vi.restoreAllMocks()
})

describe('display profile (India migration Phase 2C)', () => {
  it('keeps the legacy Nepal display by default', () => {
    expect(tzLabel()).toBe('NPT')
    expect(fmtDateTime('2026-10-01T03:15:00Z')).toBe('01 Oct 2026, 09:00:00 NPT')
  })

  it('shows the same UTC instant in India time once the profile says so', () => {
    setDisplayProfile(INDIA)
    expect(tzLabel()).toBe('IST')
    expect(fmtDateTime('2026-10-01T03:30:00Z')).toContain('09:00:00')
    expect(fmtDateTime('2026-10-01T03:30:00Z')).toMatch(/IST$/)
    // 15 minutes of difference between the two zones for the same instant
    expect(fmtDateTime('2026-10-01T03:15:00Z')).toContain('08:45:00')
  })

  it('formats dates in the display zone (a UTC evening is already the next IST day)', () => {
    setDisplayProfile(INDIA)
    expect(fmtDate('2026-10-01T20:00:00Z')).toBe('02 Oct 2026')
    expect(fmtDate('2026-10-01')).toBe('2026-10-01') // plain period keys are already local
  })

  it('ignores an incomplete or unknown-zone profile', () => {
    setDisplayProfile({})
    setDisplayProfile({ display_timezone: 'Not/AZone', display_timezone_label: 'XXX' })
    expect(tzLabel()).toBe('NPT')
  })

  it('loads the profile from the API and falls back silently when it is unavailable', async () => {
    vi.spyOn(http, 'get').mockResolvedValueOnce({ data: INDIA } as never)
    expect(await loadProfile()).toEqual(INDIA)
    expect(tzLabel()).toBe('IST')
    setDisplayProfile(NEPAL)
    vi.spyOn(http, 'get').mockRejectedValueOnce(new Error('network'))
    expect(await loadProfile()).toBeNull()
    expect(tzLabel()).toBe('NPT')
  })
})
