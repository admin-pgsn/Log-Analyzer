// Consistent date/time formatting (IB-3, OPEN-06). The API returns UTC instants with an
// offset; they are SHOWN in the deployment's display zone and labelled with its label. The
// default is the legacy Nepal profile (Asia/Kathmandu, NPT); the real zone and label come from
// GET /api/profile (see loadProfile in api/client.ts) and are set once at start-up with
// setDisplayProfile. Nothing here re-interprets a timestamp: only the display changes.
import type { DisplayProfile } from '../../types/cdr-search/types'

export let TZ = 'Asia/Kathmandu'
export let TZ_LABEL = 'NPT'

let dtFmt: Intl.DateTimeFormat
let dFmt: Intl.DateTimeFormat

function buildFormatters(): void {
  dtFmt = new Intl.DateTimeFormat('en-GB', {
    timeZone: TZ, year: 'numeric', month: 'short', day: '2-digit',
    hour: '2-digit', minute: '2-digit', second: '2-digit', hour12: false,
  })
  dFmt = new Intl.DateTimeFormat('en-GB', { timeZone: TZ, year: 'numeric', month: 'short', day: '2-digit' })
}
buildFormatters()

/** Apply the deployment profile ({display_timezone, display_timezone_label}); invalid zones are ignored. */
export function setDisplayProfile(profile: DisplayProfile | null | undefined): void {
  const zone = profile?.display_timezone
  if (!zone) return
  try {
    new Intl.DateTimeFormat('en-GB', { timeZone: zone })
  } catch {
    return // unknown zone: keep the current display zone
  }
  TZ = zone
  TZ_LABEL = profile.display_timezone_label || zone
  buildFormatters()
}

/** Label of the display zone, as given by the API profile, for column and chart captions. */
export const tzLabel = (): string => TZ_LABEL

export function fmtDateTime(value: string | number | Date | null | undefined): string {
  if (!value) return '—'
  const d = new Date(value)
  return Number.isNaN(d.getTime()) ? String(value) : `${dtFmt.format(d)} ${TZ_LABEL}`
}

export function fmtDate(value: string | number | Date | null | undefined): string {
  if (!value) return '—'
  // Plain YYYY-MM-DD period keys are already local dates.
  if (typeof value === 'string' && /^\d{4}-\d{2}(-\d{2})?$/.test(value)) return value
  const d = new Date(value)
  return Number.isNaN(d.getTime()) ? String(value) : dFmt.format(d)
}

export function fmtDuration(seconds: number | string | null | undefined): string {
  if (seconds === null || seconds === undefined) return '—'
  const s = Math.round(Number(seconds))
  const h = Math.floor(s / 3600)
  const m = Math.floor((s % 3600) / 60)
  const r = s % 60
  if (h) return `${h}h ${m}m ${r}s`
  if (m) return `${m}m ${r}s`
  return `${r}s`
}

export function fmtNumber(n: number | string | null | undefined): string {
  if (n === null || n === undefined) return '—'
  return Number(n).toLocaleString('en-IN')
}

export function dash<T>(v: T | null | undefined | ''): T | string {
  return v === null || v === undefined || v === '' ? '—' : v
}

export function directionLabel(d: string): string {
  const labels: Record<string, string> = { OUT: 'Outgoing', IN: 'Incoming', UNKNOWN: 'Unknown' }
  return labels[d] || d
}
