import { useState } from 'react'
import { NavLink, Outlet } from 'react-router'
import {
  Activity, AlertTriangle, BarChart3, FileText, Fingerprint, GitMerge, LayoutDashboard, Menu, Network, Search,
  ShieldAlert, Users, type LucideIcon,
} from 'lucide-react'
import { api, getAnalystId, setAnalystId } from '../../api/cdr-search/client'
import { useCase } from '../../state/cdr-search/CaseContext'
import { useApi } from '../../hooks/cdr-search/useApi'

export interface NavItem {
  to: string
  label: string
  icon: LucideIcon
  end?: boolean
}

export const NAV: NavItem[] = [
  { to: '/', label: 'Dashboard', icon: LayoutDashboard, end: true },
  { to: '/search', label: 'Advanced Search', icon: Search },
  { to: '/graph', label: 'Call Graph', icon: Network },
  { to: '/frequency', label: 'Frequency & Behaviour', icon: BarChart3 },
  { to: '/contacts', label: 'Contacts', icon: Users },
  { to: '/devices', label: 'Devices & SIMs', icon: Fingerprint },
  { to: '/merge', label: 'Merge Analysis', icon: GitMerge },
  { to: '/report', label: 'Analysis Report', icon: FileText },
  { to: '/anomalies', label: 'Communication Anomalies', icon: ShieldAlert },
]

export default function Layout() {
  const { caseId, setCaseId, cases, casesLoading, casesError, reloadCases } = useCase()
  const [open, setOpen] = useState(false)
  const [analyst, setAnalyst] = useState(getAnalystId())
  const health = useApi(() => api.health(), [])
  // The authorisation notice is shown once, on the landing page of the section, not on every page.

  return (
    <div className="shell">
      <a href="#main" className="skip-link">Skip to content</a>
      <aside className={`sidebar ${open ? 'open' : ''}`}>
        <div className="brand"><Activity size={20} aria-hidden="true" /> CDR Investigation</div>
        <nav aria-label="Main">
          {NAV.map(({ to, label, icon: Icon, end }) => (
            <NavLink key={to} to={to} end={end} onClick={() => setOpen(false)}
                     className={({ isActive }) => `nav-link ${isActive ? 'active' : ''}`}>
              <Icon size={16} aria-hidden="true" /> {label}
            </NavLink>
          ))}
        </nav>
        <p className="sidebar-foot muted small">Search & Communication Analysis</p>
      </aside>
      <div className="main-col">
        <header className="topbar">
          <button className="btn btn-icon menu-btn" onClick={() => setOpen((o) => !o)} aria-label="Toggle navigation">
            <Menu size={18} />
          </button>
          <label className="inline">
            <span>Case</span>
            <select value={caseId} onChange={(e) => setCaseId(e.target.value)} disabled={casesLoading || !cases.length}
                    aria-label="Active case">
              {!cases.length && <option value="">{casesLoading ? 'Loading…' : 'No cases'}</option>}
              {cases.map((c) => <option key={c.case_id} value={c.case_id}>{c.case_id} ({c.record_count} records)</option>)}
            </select>
          </label>
          {casesError && (
            <span className="error-inline" role="alert"><AlertTriangle size={14} aria-hidden="true" /> {casesError}
              <button className="btn btn-sm" onClick={reloadCases}>Retry</button></span>
          )}
          <div className="spacer" />
          <label className="inline" title="Development identity only – sent as X-Analyst-Id. Not authentication.">
            <span>Analyst (dev)</span>
            <input value={analyst} size={12} onChange={(e) => setAnalyst(e.target.value)}
                   onBlur={() => setAnalystId(analyst.trim() || 'dev-analyst')} aria-label="Analyst id (development)" />
          </label>
        </header>
        {health.error && <div className="dev-banner" role="alert">API unavailable: {health.error}</div>}
        <main id="main" className="content">
          <Outlet />
        </main>
      </div>
    </div>
  )
}
