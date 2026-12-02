import { describe, expect, it } from 'vitest'
import { clean, errorMessage } from '../../api/cdr-search/client'
import { radialLayout } from '../../components/cdr-search/graphLayout'
import { fmtDateTime, fmtDuration } from '../../lib/cdr-search/format'

describe('api client helpers', () => {
  it('drops empty filters but keeps zero and leading-zero strings', () => {
    expect(clean({ a: '', b: null, c: undefined, d: [], e: 0, number: '0002' })).toEqual({ e: 0, number: '0002' })
  })
  it('produces safe error messages', () => {
    expect(errorMessage({ response: { status: 403, data: { detail: 'Not authorised' } } })).toBe('Not authorised')
    expect(errorMessage({ response: { status: 422, data: { detail: [{ loc: ['query', 'case_id'], msg: 'required' }] } } }))
      .toBe('case_id: required')
    expect(errorMessage({ response: { status: 500, data: {} } })).toBe('Request failed (HTTP 500).')
    expect(errorMessage({})).toMatch(/Cannot reach the API/)
  })
})

describe('formatting', () => {
  it('formats in Asia/Kathmandu (NPT, never IST) and handles missing durations', () => {
    expect(fmtDateTime('2026-10-01T03:15:00Z')).toContain('09:00:00')
    expect(fmtDateTime('2026-10-01T03:15:00Z')).toMatch(/NPT$/)
    expect(fmtDateTime('2026-10-01T03:15:00Z')).not.toMatch(/IST/)
    expect(fmtDuration(null)).toBe('—')
    expect(fmtDuration(3725)).toBe('1h 2m 5s')
  })
})

describe('graph layout', () => {
  it('is deterministic and centres the focus node', () => {
    const nodes = [{ id: 'a' }, { id: 'b' }, { id: 'c' }]
    const edges = [{ source: 'a', target: 'b' }, { source: 'b', target: 'c' }]
    const p1 = radialLayout(nodes, edges, 'b')
    const p2 = radialLayout(nodes, edges, 'b')
    expect(p1.get('b')).toEqual({ x: 0, y: 0 })
    expect([...p1.entries()]).toEqual([...p2.entries()])
    expect(new Set([...p1.values()].map((v) => `${v.x},${v.y}`)).size).toBe(3)
  })
})
