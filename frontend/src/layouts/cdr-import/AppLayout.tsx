import {
  AlertTriangle,
  Activity,
  Briefcase,
  ChevronDown,
  Columns3,
  FileUp,
  History,
  Menu,
  Settings2,
  ShieldCheck,
} from "lucide-react";
import { useState } from "react";
import { NavLink, Outlet, useLocation } from "react-router";

import { CaseSelect } from "../../components/cdr-import/CaseSelect";
import { useAppState } from "../../state/cdr-import/AppState";

// Developer 1 navigation only. Progress and errors open the newest import of the
// selected case (resolved by LatestImportRedirect).
const NAV = [
  { to: "/upload", label: "CDR Upload", icon: FileUp },
  { to: "/import/settings", label: "Import Wizard", icon: Settings2 },
  { to: "/import/mapping", label: "Field Mapping", icon: Columns3 },
  { to: "/imports/latest/progress", label: "Import Progress", icon: Activity, match: "/progress" },
  { to: "/imports", label: "Import History", icon: History, end: true },
  { to: "/imports/latest/errors", label: "Validation Errors", icon: AlertTriangle, match: "/errors" },
];

export function AppLayout() {
  const [open, setOpen] = useState(false); // mobile drawer
  const [collapsed, setCollapsed] = useState(false); // desktop sidebar
  const location = useLocation();
  const { analyst, authError } = useAppState();
  const initials = analyst.name.split(/[\s._@-]+/).filter(Boolean).map((p) => p[0]).join("").slice(0, 2).toUpperCase();

  const isActive = (item: (typeof NAV)[number], navActive: boolean) =>
    item.match ? location.pathname.endsWith(item.match) : navActive;

  return (
    <div className={`app-shell${collapsed ? " sidebar-collapsed" : ""}`}>
      <aside className={`sidebar${open ? " open" : ""}`} aria-label="Main navigation">
        <div className="sidebar-brand">
          <div className="sidebar-brand-mark"><ShieldCheck size={18} /></div>
          <div className="sidebar-brand-text">CDR Analysis<small>Import &amp; Evidence</small></div>
        </div>
        <div className="sidebar-section">Data Import</div>
        <nav className="sidebar-nav">
          {NAV.map((item) => (
            <NavLink
              key={item.label}
              to={item.to}
              end={item.end}
              onClick={() => setOpen(false)}
              className={({ isActive: navActive }) =>
                `sidebar-link${isActive(item, navActive) ? " active" : ""}`}
            >
              <item.icon size={18} />
              <span>{item.label}</span>
            </NavLink>
          ))}
        </nav>
        <div className="sidebar-footer">Import &amp; Evidence · v0.1</div>
      </aside>
      <div className={`sidebar-backdrop${open ? " open" : ""}`} onClick={() => setOpen(false)} />

      <div className="main">
        <header className="topbar">
          <button className="icon-btn topbar-menu" aria-label="Toggle navigation"
                  onClick={() => (window.matchMedia("(max-width: 900px)").matches
                    ? setOpen(true) : setCollapsed((c) => !c))}>
            <Menu size={20} />
          </button>
          <div className="topbar-case">
            <Briefcase size={16} className="topbar-case-icon" aria-hidden />
            <label htmlFor="case-select">Case</label>
            <CaseSelect id="case-select" className="select select-sm topbar-case-select" />
          </div>
          <div className="topbar-spacer" />
          <div className="analyst" title={analyst.role}>
            <div className="analyst-avatar" aria-hidden>{initials}</div>
            <div className="analyst-text">
              <div className="analyst-name">{analyst.name}</div>
              <div className="analyst-role">{analyst.role}</div>
            </div>
            <ChevronDown size={16} className="analyst-chevron" aria-hidden />
          </div>
        </header>
        <main className="content">
          {authError && (
            <div className="notice notice-danger" role="alert" style={{ marginBottom: 18 }}>
              <span><strong>Backend sign-in failed.</strong> {authError}</span>
            </div>
          )}
          <Outlet />
        </main>
      </div>
    </div>
  );
}
