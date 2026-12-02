/**
 * Common application shell: navy sidebar with the eight sections, top bar with page title,
 * breadcrumbs, case context and session state, and the section tabs of case screens.
 * Plain links (full page loads; no router dependency). Nothing here grants access: the server
 * decides every operation (M-03 decision contract pending), and no identity, role, case or
 * notification is invented - the session line shows the real session state.
 */
import type { ReactNode } from "react";

import type { AuthSession } from "../../auth/cdr-location/session";
import { Icon, SECTION_ICONS } from "../../components/cdr-location/Icon";
import { SessionStatus } from "../../components/cdr-location/SessionStatus";
import { CASE_SECTIONS, SECTIONS, sectionById, sectionOfRoute, sectionOfView, type SectionId } from "./navigation";
import { CASE_VIEW_TITLES, appPath, casePath, type CaseView, type Route } from "./routes";

function caseOf(route: Route): string | null {
  return route.kind === "case-overview" || route.kind === "case-map" || route.kind === "case-view" ? route.caseId : null;
}

function currentView(route: Route): CaseView | "map" | null {
  if (route.kind === "case-map") return "map";
  if (route.kind === "case-view") return route.view;
  return null;
}

function sectionHref(id: SectionId, caseId: string | null): string | null {
  if (id === "home") return appPath("/"); // CDR-HOST
  if (id === "towers") return appPath("/towers");
  return caseId ? casePath(caseId, sectionById(id).views[0]) : null;
}

export function Sidebar({ route }: { route: Route }) {
  const caseId = caseOf(route);
  const active = sectionOfRoute(route);
  return (
    <aside className="sidebar" aria-label="Application">
      <div className="sidebar-brand">
        <h1>CDR Analysis – D3</h1>
        <p>Location, Investigation &amp; Reporting</p>
      </div>
      <nav className="sidebar-nav" aria-label="Main navigation">
        <ul>
          {SECTIONS.map((s) => {
            const href = sectionHref(s.id, caseId);
            return (
              <li key={s.id} data-section-id={s.id}>
                {href ? (
                  <a href={href} aria-current={active === s.id ? "page" : undefined}>
                    <Icon name={SECTION_ICONS[s.id]} />
                    <span data-label>{s.title}</span>
                  </a>
                ) : (
                  <span className="sidebar-disabled" title="Open a case first (from the platform shell)">
                    <Icon name={SECTION_ICONS[s.id]} />
                    <span data-label>{s.title}</span>
                    <small>open a case first</small>
                  </span>
                )}
              </li>
            );
          })}
        </ul>
      </nav>
      {caseId && (
        <p className="sidebar-case">
          <Icon name="case" size={16} /> Case <a href={casePath(caseId)}>{caseId}</a>
        </p>
      )}
      <p className="sidebar-footer">D3 Phase 1 · development build</p>
    </aside>
  );
}

function pageTitle(route: Route): string {
  switch (route.kind) {
    case "home":
      return sectionById("home").title;
    case "towers":
      return sectionById("towers").title;
    case "case-overview":
      return "Case workspace";
    case "case-map":
    case "case-view": {
      const view = currentView(route) as CaseView | "map";
      return sectionOfView(view)?.title ?? CASE_VIEW_TITLES[view];
    }
    default:
      return "Page not found";
  }
}

export function TopBar({ route, session, status }: { route: Route; session: AuthSession; status?: ReactNode }) {
  const caseId = caseOf(route);
  const view = currentView(route);
  const section = view ? sectionOfView(view) : undefined;
  const crumbs: Array<{ label: string; href?: string }> = [{ label: "Home", href: appPath("/") }];
  if (route.kind === "towers") crumbs.push({ label: sectionById("towers").title });
  if (caseId) crumbs.push({ label: caseId, href: casePath(caseId) });
  if (section && caseId) crumbs.push({ label: section.title, href: casePath(caseId, section.views[0]) });
  if (view) crumbs.push({ label: CASE_VIEW_TITLES[view] });
  return (
    <header className="topbar">
      <div className="topbar-title">
        <p className="page-title">{pageTitle(route)}</p>
        <nav aria-label="Breadcrumb" className="breadcrumbs">
          <ol>
            {crumbs.map((c, i) => (
              <li key={i}>{c.href && i < crumbs.length - 1 ? <a href={c.href}>{c.label}</a> : <span aria-current={i === crumbs.length - 1 ? "page" : undefined}>{c.label}</span>}</li>
            ))}
          </ol>
        </nav>
      </div>
      <div className="topbar-context">
        {status}
        {caseId && (
          <span className="case-chip" data-case={caseId}>
            <span className="case-chip-label">Case</span> <strong>{caseId}</strong>
          </span>
        )}
        <SessionStatus session={session} />
      </div>
    </header>
  );
}

/** Tabs of the current section (class `case-nav`: the current screen has aria-current). */
export function SectionTabs({ caseId, current }: { caseId: string; current: CaseView | "map" }) {
  const section = sectionOfView(current);
  if (!section) return null;
  return (
    <nav className="case-nav section-tabs" aria-label={`${section.title} screens`}>
      <p className="section-description">{section.description}</p>
      <ul>
        {section.views.map((v) => (
          <li key={v}>
            <a href={casePath(caseId, v)} aria-current={v === current ? "page" : undefined}>
              {CASE_VIEW_TITLES[v]}
            </a>
          </li>
        ))}
      </ul>
    </nav>
  );
}

/** All case sections and their screens as cards (case overview). */
export function CaseSectionCards({ caseId }: { caseId: string }) {
  return (
    <nav className="case-nav section-cards" aria-label="Case screens">
      <ul>
        {CASE_SECTIONS.map((s) => (
          <li key={s.id} className="card">
            <h3>{s.title}</h3>
            <p>{s.description}</p>
            <ul>
              {s.views.map((v) => (
                <li key={v}>
                  <a href={casePath(caseId, v)}>{CASE_VIEW_TITLES[v]}</a>
                </li>
              ))}
            </ul>
          </li>
        ))}
        <li className="card">
          <h3>{sectionById("towers").title}</h3>
          <p>{sectionById("towers").description}</p>
          <ul>
            <li>
              <a href={appPath("/towers")}>Tower master data</a>
            </li>
          </ul>
        </li>
      </ul>
    </nav>
  );
}

export function Shell({ route, session, banner, children }: { route: Route; session: AuthSession; banner: ReactNode; children: ReactNode }) {
  return (
    <div className="app">
      <div className="app-body">
        <Sidebar route={route} />
        <div className="app-column">
          <TopBar route={route} session={session} status={banner} />
          <main>{children}</main>
        </div>
      </div>
    </div>
  );
}
