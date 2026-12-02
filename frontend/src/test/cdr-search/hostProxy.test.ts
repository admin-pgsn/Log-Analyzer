// CDR-HOST: URL rewrite used by the host-application build (VITE_CDR_PROXY=1).
import { describe, expect, it } from 'vitest'
import { proxyUrl } from '../../api/cdr-search/client'
import { BASE_PATH, withBase } from '../../lib/cdr-search/basePath'

describe('host proxy URL rewrite', () => {
  it('maps /api/cdr/<x> to the D2 proxy and any other absolute path to the d2-root proxy', () => {
    expect(proxyUrl('/api/cdr/search')).toBe('/api/cdr/proxy/d2/search')
    expect(proxyUrl('/api/cdr/analytics/summary')).toBe('/api/cdr/proxy/d2/analytics/summary')
    expect(proxyUrl('/health')).toBe('/api/cdr/proxy/d2-root/health')
    expect(proxyUrl('/api/profile')).toBe('/api/cdr/proxy/d2-root/api/profile')
  })
  it('never rewrites twice and leaves non-absolute URLs alone', () => {
    expect(proxyUrl('/api/cdr/proxy/d2/search')).toBe('/api/cdr/proxy/d2/search')
    expect(proxyUrl('https://example.org/x')).toBe('https://example.org/x')
    expect(proxyUrl('//example.org/x')).toBe('//example.org/x')
    expect(proxyUrl(undefined)).toBe(undefined)
  })
  it('keeps the site-root behaviour when Vite base is "/"', () => {
    expect(BASE_PATH).toBe('')
    expect(withBase('/search')).toBe('/search')
  })
})
