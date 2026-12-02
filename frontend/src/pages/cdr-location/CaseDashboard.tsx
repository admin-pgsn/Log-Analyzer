/**
 * Case Workspace landing page: one unified CDR dashboard.
 *
 * Only existing, unchanged API calls (all GET, no new endpoint, no new permission):
 *   - tower register          GET /api/cdr/towers?limit=200            (Map & Location: located towers only)
 *   - tower import batches    GET /api/cdr/towers/imports?limit=5      (Import & Evidence)
 *   - audit events            GET /api/cdr/cases/{case}/audit?limit=5  (Audit & Custody)
 *   - reports                 GET /api/cdr/cases/{case}/reports        (PDF Report)
 * Subscriber events, timeline and call graph need an identifier typed on their own page, so this page
 * shows no event, graph or timeline data: it links to those pages. Nothing is invented; a refused or empty
 * call is shown as such (the server decides every access).
 */
import { useEffect, useMemo } from "react";

import type { FetchLike } from "../../api/cdr-location/client";
import { casePrefix, query } from "../../api/cdr-location/request";
import { useApiCall } from "../../api/cdr-location/useApiCall";
import { casePath } from "../../app/cdr-location/routes";
import { useCaseId } from "../../app/cdr-location/CaseContext";
import { CallStatus, EmptyState } from "../../components/cdr-location/ApiStatus";
import { asArray, text } from "../../components/cdr-location/format";
import { Icon } from "../../components/cdr-location/Icon";
import { LazyMapShell } from "../../components/cdr-location/map/LazyMapShell";
import type { MapPoint } from "../../components/cdr-location/map/MapShell";

type Tower = { tower_version_id: string; latitude?: number | null; longitude?: number | null };
type Batch = { batch_id: string; status?: string; created_at?: string; counts?: Record<string, number | null> };
type AuditRow = { event_id: string; event_type?: string; occurred_at?: string; actor?: string | null; outcome?: string | null };
type Report = { report_id: string; format?: string; created_at?: string; certified?: boolean };

const TOWER_LIMIT = 200;
/** India profile (VITE_D3_TOWER_PROFILE=india): the preview asks the existing tower filter for MCC 404 and 405 only (Nepal towers stay stored, they are just not requested). */
const INDIA_PROFILE = String((import.meta.env as Record<string, unknown>).VITE_D3_TOWER_PROFILE ?? "").toLowerCase() === "india";

/** Navigate to a link of the shared workspace shell (other app, same sign-in); falls back to nothing if the shell is absent. */
function ShellLink({ section, children }: { section: string; children: string }) {
  const go = () => {
    const a = document.querySelector<HTMLAnchorElement>(`a[data-section="${section}"]`);
    if (a) window.location.assign(a.href);
  };
  return (
    <button type="button" className="dash-linkbtn" onClick={go} data-shell-link={section}>
      {children}
    </button>
  );
}

function Panel({ id, title, icon, wide, children }: { id: string; title: string; icon: Parameters<typeof Icon>[0]["name"]; wide?: boolean; children: React.ReactNode }) {
  return (
    <section className={`dash-panel${wide ? " dash-wide" : ""}`} data-panel={id} aria-labelledby={`dash-${id}-h`}>
      <h3 id={`dash-${id}-h`}>
        <Icon name={icon} size={18} /> {title}
      </h3>
      {children}
    </section>
  );
}

export function CaseDashboard({ fetchImpl }: { fetchImpl?: FetchLike }) {
  const caseId = useCaseId();
  const towers = useApiCall<Tower[]>(fetchImpl);
  const towers405 = useApiCall<Tower[]>(fetchImpl); // India profile only (MCC 405); idle otherwise
  const batches = useApiCall<Batch[]>(fetchImpl);
  const audit = useApiCall<AuditRow[]>(fetchImpl);
  const reports = useApiCall<Report[]>(fetchImpl);
  const runTowers = towers.run, runTowers405 = towers405.run, runBatches = batches.run, runAudit = audit.run, runReports = reports.run;

  useEffect(() => {
    const prefix = casePrefix(caseId);
    if (INDIA_PROFILE) {
      void runTowers({ method: "GET", path: "/api/cdr/towers" + query({ limit: TOWER_LIMIT, mcc: "404" }) });
      void runTowers405({ method: "GET", path: "/api/cdr/towers" + query({ limit: TOWER_LIMIT, mcc: "405" }) });
    } else {
      void runTowers({ method: "GET", path: "/api/cdr/towers" + query({ limit: TOWER_LIMIT }) });
    }
    void runBatches({ method: "GET", path: "/api/cdr/towers/imports" + query({ limit: 5 }) });
    void runAudit({ method: "GET", path: `${prefix}/audit` + query({ limit: 5 }) });
    void runReports({ method: "GET", path: `${prefix}/reports` });
  }, [caseId, runTowers, runTowers405, runBatches, runAudit, runReports]);

  const towerRows = useMemo(() => {
    if (towers.state.status !== "success") return null;
    const rows = asArray<Tower>(towers.state.envelope.data);
    if (!INDIA_PROFILE) return rows;
    if (towers405.state.status !== "success") return null; // wait for both MCC queries
    return [...rows, ...asArray<Tower>(towers405.state.envelope.data)];
  }, [towers.state, towers405.state]);
  const points: MapPoint[] = useMemo(
    () =>
      (towerRows ?? [])
        .filter((t) => typeof t.latitude === "number" && typeof t.longitude === "number")
        .map((t) => ({ id: t.tower_version_id, latitude: t.latitude as number, longitude: t.longitude as number })),
    [towerRows],
  );
  const batchRows = batches.state.status === "success" ? asArray<Batch>(batches.state.envelope.data) : null;
  const auditRows = audit.state.status === "success" ? asArray<AuditRow>(audit.state.envelope.data) : null;
  const reportRows = reports.state.status === "success" ? asArray<Report>(reports.state.envelope.data) : null;

  return (
    <div className="dashboard" data-screen="case-dashboard">
      <div className="dash-grid">
        <Panel id="map" title="Map & Location" icon="location" wide>
          <p className="sub">
            {towerRows === null
              ? "Serving-tower master data."
              : `${points.length} located tower${points.length === 1 ? "" : "s"} from the tower master data${
                  towerRows.length !== points.length ? ` (${towerRows.length - points.length} without coordinates are not drawn)` : ""
                }. Positions are approximate tower sites, never a device position.`}
          </p>
          <CallStatus state={towers.state} />
          {INDIA_PROFILE && <CallStatus state={towers405.state} />}
          {towerRows && points.length === 0 && <EmptyState>No located towers in the tower master data.</EmptyState>}
          {points.length > 0 && (
            <div className="dash-map" data-dash-map>
              <LazyMapShell points={points} fit />
            </div>
          )}
          <p className="dash-links">
            <a href={casePath(caseId, "map")}>Open Map &amp; Location</a>
          </p>
        </Panel>

        <Panel id="summary" title="Investigation Summary" icon="investigation">
          <p className="sub">Observed facts, derived indicators and system warnings for the case. The summary is read-only and is the base of the reports.</p>
          <p className="dash-links">
            <a href={casePath(caseId, "summary")}>Open Investigation Summary</a>
          </p>
        </Panel>

        <Panel id="import" title="Import & Evidence" icon="upload">
          <CallStatus state={batches.state} />
          {batchRows && batchRows.length === 0 && <EmptyState>No tower import batches.</EmptyState>}
          {batchRows && batchRows.length > 0 && (
            <table className="data-table compact">
              <caption className="visually-hidden">Recent import batches</caption>
              <thead><tr><th>Created</th><th>Status</th><th>Rows</th></tr></thead>
              <tbody>
                {batchRows.map((b) => (
                  <tr key={b.batch_id}>
                    <td>{text(b.created_at)}</td>
                    <td>{b.status === "awaiting_release" ? "PENDING REVIEW" : text(b.status)}</td>
                    <td>{text(b.counts?.total)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
          <p className="dash-links">
            <ShellLink section="import">Open Import &amp; Evidence</ShellLink>
          </p>
        </Panel>

        <Panel id="search" title="Search & Analytics" icon="records">
          <p className="sub">Search the case records and run frequency, contact, device and anomaly analytics. Enter the number on the search page.</p>
          <p className="dash-links">
            <ShellLink section="search">Open Search &amp; Analytics</ShellLink>
          </p>
        </Panel>

        <Panel id="graph" title="Call Graph" icon="records">
          <p className="sub">Contacts and links of an identifier. The graph is built on its page from the identifier you enter; nothing is precomputed here.</p>
          <p className="dash-links">
            <ShellLink section="graph">Open Call Graph</ShellLink>
          </p>
        </Panel>

        <Panel id="timeline" title="Timeline" icon="clock">
          <p className="sub">Masked CDR events of one identifier with source file, row and evidence status. Enter the identifier on the timeline page.</p>
          <p className="dash-links">
            <a href={casePath(caseId, "timeline")}>Open Timeline</a>
          </p>
        </Panel>

        <Panel id="co-location" title="Co-location" icon="records">
          <p className="sub">Identifiers seen at the same tower in the same time window. Choose the identifiers on the co-location page; results are indicators, not proof.</p>
          <p className="dash-links">
            <a href={casePath(caseId, "co-location")}>Open Co-location</a>
          </p>
        </Panel>

        <Panel id="audit" title="Audit & Custody" icon="audit" wide>
          <CallStatus state={audit.state} />
          {auditRows && auditRows.length === 0 && <EmptyState>No audit events recorded for this case.</EmptyState>}
          {auditRows && auditRows.length > 0 && (
            <table className="data-table compact">
              <caption className="visually-hidden">Latest audit events</caption>
              <thead><tr><th>Occurred</th><th>Event</th><th>Actor</th><th>Outcome</th></tr></thead>
              <tbody>
                {auditRows.map((e) => (
                  <tr key={e.event_id}>
                    <td>{text(e.occurred_at)}</td>
                    <td>{text(e.event_type)}</td>
                    <td>{text(e.actor)}</td>
                    <td>{text(e.outcome)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
          <p className="dash-links">
            <a href={casePath(caseId, "audit")}>Open Audit &amp; Custody</a>
          </p>
        </Panel>

        <Panel id="report" title="PDF Report" icon="reports">
          <CallStatus state={reports.state} />
          {reportRows && (
            <p className="sub">
              {reportRows.length} report{reportRows.length === 1 ? "" : "s"} stored for this case. Reports are development
              output and are not certified.
            </p>
          )}
          <div data-section="report-link">
            <p className="dash-links">
              <a className="dash-primary" href={casePath(caseId, "reports")} data-action="create-report">
                Open PDF Report
              </a>
            </p>
            <p className="sub">Whether you may create a report is decided by the server when you submit.</p>
          </div>
        </Panel>
      </div>
    </div>
  );
}
