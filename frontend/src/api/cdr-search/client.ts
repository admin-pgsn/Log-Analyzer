// Centralised API client. All search and analytics calculations happen in the
// backend – this module only transports parameters and results.
import axios, { type AxiosError } from 'axios'
import { setDisplayProfile } from '../../lib/cdr-search/format'
import type {
  AnomaliesResponse, ApiData, BehaviourResponse, CaseList, CdrRecordDetail, CommonContactsResponse, DeviceAssociationsResponse, DisplayProfile,
  FilterOptions, FrequencyResponse, GeoStatus, GraphResponse, LinksResponse, MergeResponse, Params, SearchResponse, SummaryResponse,
  TopContactsResponse,
} from '../../types/cdr-search/types'

const ANALYST_KEY = 'cdr.analystId'

export function getAnalystId(): string {
  try {
    return localStorage.getItem(ANALYST_KEY) || import.meta.env.VITE_DEV_ANALYST_ID || 'dev-analyst'
  } catch {
    return 'dev-analyst'
  }
}

export function setAnalystId(id: string): void {
  try { localStorage.setItem(ANALYST_KEY, id) } catch { /* storage unavailable */ }
}

export const http = axios.create({
  baseURL: import.meta.env.VITE_SEARCH_API_BASE_URL || '',
  timeout: 60000,
  // FastAPI reads repeated keys for list params: numbers=a&numbers=b
  paramsSerializer: { indexes: null },
})

// CDR-HOST: when built for the host application (VITE_CDR_PROXY=1) every browser call goes through the host's same-origin
// proxy: /api/cdr/<x> -> /api/cdr/proxy/d2/<x> (D2 backend /api/cdr/<x>); any other absolute path (/health, /api/profile, ...)
// -> /api/cdr/proxy/d2-root/<path> (D2 backend /<path>). Authentication is the host's cookie session; the browser sends no
// analyst identity (the host sets the real one).
export const CDR_PROXY: boolean = import.meta.env.VITE_CDR_PROXY === '1'

/** Rewrite an absolute backend path for the host proxy. Anything that is not an absolute same-origin path is returned unchanged. */
export function proxyUrl<T>(url: T): T | string {
  if (typeof url !== 'string' || !url.startsWith('/') || url.startsWith('//')) return url
  if (url.startsWith('/api/cdr/proxy/')) return url
  if (url.startsWith('/api/cdr/')) return '/api/cdr/proxy/d2/' + url.slice('/api/cdr/'.length)
  return '/api/cdr/proxy/d2-root/' + url.slice(1)
}

http.interceptors.request.use((config) => {
  if (CDR_PROXY) {
    // CDR-HOST: no browser-supplied identity; the host proxy strips/sets X-Analyst-Id itself.
    config.url = proxyUrl(config.url)
    return config
  }
  // Development identity only – see documentation/architecture.md (Security).
  config.headers['X-Analyst-Id'] = getAnalystId()
  return config
})

interface ProblemDetail {
  loc?: Array<string | number>
  msg: string
}

/** Turn an axios error into a safe, human-readable message. */
export function errorMessage(err: unknown): string | null {
  if (!err) return null
  const e = err as AxiosError<{ detail?: string | ProblemDetail[] }>
  const detail = e.response?.data?.detail
  if (typeof detail === 'string') return detail
  if (Array.isArray(detail)) {
    return detail.map((d) => `${(d.loc || []).slice(1).join('.')}: ${d.msg}`).join('; ')
  }
  if (e.response) return `Request failed (HTTP ${e.response.status}).`
  if (e.code === 'ECONNABORTED') return 'The request timed out.'
  return 'Cannot reach the API server. Is the backend running on port 8000?'
}

/** Drop empty values so they are not sent as filters. */
export function clean(params: Params = {}): Params {
  const out: Params = {}
  Object.entries(params).forEach(([k, v]) => {
    if (v === undefined || v === null || v === '') return
    if (Array.isArray(v) && v.length === 0) return
    out[k] = v
  })
  return out
}

// The answer type is stated per endpoint below; endpoints whose pages are not converted yet answer ApiData (any).
const get = <T = ApiData>(url: string, params?: Params): Promise<T> => http.get<T>(url, { params: clean(params) }).then((r) => r.data)

export interface ReportDownload {
  blob: Blob
  sha256: string | null
  filename: string
}

export const api = {
  health: () => get('/health'),
  cases: () => get<CaseList>('/api/cdr/cases'),
  filterOptions: (caseId: string) => get<FilterOptions>('/api/cdr/filter-options', { case_id: caseId }),
  geoStatus: () => get<GeoStatus>('/api/cdr/integrations/geo/status'),
  search: (params: Params) => get<SearchResponse>('/api/cdr/search', params),
  record: (caseId: string, recordId: string) => get<CdrRecordDetail>(`/api/cdr/records/${encodeURIComponent(recordId)}`, { case_id: caseId }),
  exportCsv: (params: Params) => http.get<Blob>('/api/cdr/search/export', { params: clean(params), responseType: 'blob' }),
  summary: (params: Params) => get<SummaryResponse>('/api/cdr/analytics/summary', params),
  graph: (params: Params) => get<GraphResponse>('/api/cdr/analytics/graph', params),
  labels: (params: Params) => get('/api/cdr/labels', params),
  setLabel: (params: Params, body: unknown): Promise<ApiData> => http.put('/api/cdr/labels', body, { params: clean(params) }).then((r) => r.data),
  clearLabel: (params: Params): Promise<ApiData> => http.delete('/api/cdr/labels', { params: clean(params) }).then((r) => r.data),
  labelHistory: (params: Params) => get('/api/cdr/labels/history', params),
  links: (params: Params) => get<LinksResponse>('/api/cdr/analytics/links', params),
  merge: (params: Params) => get<MergeResponse>('/api/cdr/analytics/merge', params),
  report: (params: Params): Promise<ReportDownload> => http.get<Blob>('/api/cdr/analytics/report', { params: clean(params), responseType: 'blob' }).then((r) => ({
    blob: r.data, sha256: r.headers['x-report-sha256'] || null,
    filename: (/filename="([^"]+)"/.exec(r.headers['content-disposition'] || '') || [])[1] || `cdr_analysis_report.${params.format}`,
  })),
  frequency: (params: Params) => get<FrequencyResponse>('/api/cdr/analytics/frequency', params),
  topContacts: (params: Params) => get<TopContactsResponse>('/api/cdr/analytics/top-contacts', params),
  commonContacts: (params: Params) => get<CommonContactsResponse>('/api/cdr/analytics/common-contacts', params),
  behaviour: (params: Params) => get<BehaviourResponse>('/api/cdr/analytics/behaviour', params),
  deviceAssociations: (params: Params) => get<DeviceAssociationsResponse>('/api/cdr/analytics/device-associations', params),
  anomalies: (params: Params) => get<AnomaliesResponse>('/api/cdr/analytics/communication-anomalies', params),
  auditEvents: (params: Params) => get('/api/cdr/audit-events', params),
}

/** Fetch the deployment profile (display zone + label, active MSISDN rule) once at start-up.
 *  Failure keeps the built-in default (legacy Nepal display); times are never re-interpreted. */
export async function loadProfile(): Promise<DisplayProfile | null> {
  try {
    const { data } = await http.get<DisplayProfile>('/api/profile', { timeout: 5000 })
    setDisplayProfile(data)
    return data
  } catch {
    return null
  }
}
