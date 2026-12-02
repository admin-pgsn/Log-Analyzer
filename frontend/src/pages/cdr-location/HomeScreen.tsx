/**
 * Home dashboard. Shows only what the API actually provides:
 * * module tiles (navigation);
 * * in SAMPLE data mode only (health header X-D3-Data-Mode: SAMPLE-D3-v1): the SYNTHETIC sample
 *   cases of the DEV dataset (links only; no protected request is made for them);
 * * known integration status and the most recent tower import batches (cdr.d3.tower.read).
 * There is no case listing in production (case metadata contract pending, O-11) and no
 * cross-case statistics endpoint: nothing else is shown and nothing is invented.
 */
import { useEffect, useState } from "react";

import type { FetchLike } from "../../api/cdr-location/client";
import { fetchDataMode } from "../../api/cdr-location/health";
import { query } from "../../api/cdr-location/request";
import { useApiCall } from "../../api/cdr-location/useApiCall";
import { CallStatus, EmptyState } from "../../components/cdr-location/ApiStatus";
import { asArray, text } from "../../components/cdr-location/format";
import { Icon, SECTION_ICONS } from "../../components/cdr-location/Icon";
import { SECTIONS } from "../../app/cdr-location/navigation";
import { appPath, casePath } from "../../app/cdr-location/routes";

type Batch = { batch_id: string; status?: string; validate_only?: boolean; source_type?: string; created_at?: string; counts?: Record<string, number | null> };

export const RECENT_BATCHES = 5;
/** Case ids of the SYNTHETIC SAMPLE-D3-v1 development dataset (shown only in SAMPLE mode). */
export const SAMPLE_CASES = ["SAMPLE-CASE-001", "SAMPLE-CASE-002"] as const;

function SampleCases() {
  return (
    <section className="card sample-cases" data-section="sample-cases" aria-labelledby="sample-cases-h">
      <h3 id="sample-cases-h">
        <Icon name="case" /> Sample cases <span className="badge badge-warning">SYNTHETIC · development only</span>
      </h3>
      <p className="sub">
        Cases of the SYNTHETIC SAMPLE-D3-v1 dataset. Real case listing needs the case metadata contract (O-11). The
        server decides access to each case.
      </p>
      <div className="case-tiles">
        {SAMPLE_CASES.map((id) => (
          <a key={id} className="case-tile" href={casePath(id)} data-case-tile={id}>
            <strong>{id}</strong>
          </a>
        ))}
      </div>
    </section>
  );
}

export function HomeScreen({ fetchImpl }: { fetchImpl?: FetchLike }) {
  const batches = useApiCall<Batch[]>(fetchImpl);
  const [sampleMode, setSampleMode] = useState(false);
  const { run } = batches;
  useEffect(() => {
    void run({ method: "GET", path: "/api/cdr/towers/imports" + query({ limit: RECENT_BATCHES }) });
  }, [run]);
  useEffect(() => {
    let active = true;
    void fetchDataMode(fetchImpl).then((mode) => {
      if (active) setSampleMode(mode === "sample");
    });
    return () => {
      active = false;
    };
  }, [fetchImpl]);
  const items = batches.state.status === "success" ? asArray<Batch>(batches.state.envelope.data) : null;

  return (
    <section className="home screen" aria-labelledby="home-h" data-screen="home">
      <div className="hero" data-section="hero">
        <div>
          <h2 id="home-h">Location, Investigation &amp; Reporting</h2>
          <p>
            Analyse serving-tower locations of CDR records, correlate identifiers and produce
            verifiable reports – with case-level access control, audit and chain of custody.
          </p>
          <p className="page-description">
            Open a case from the platform shell. Case listing is not available yet (case metadata contract pending,
            decision O-11); case screens open from a case link.
          </p>
        </div>
        <svg className="hero-art" viewBox="0 0 120 120" aria-hidden="true" focusable="false">
          <path d="M60 18v84M44 102l16-60 16 60M48 80h24M52 62h16" />
          <path d="M40 34a28 28 0 0 1 40 0M30 24a42 42 0 0 1 60 0" />
        </svg>
      </div>
      <div className="module-tiles" data-section="modules">
        {SECTIONS.filter((s) => s.id !== "home").map((s) => (
          <article key={s.id} className="module-tile" data-module={s.id}>
            <Icon name={SECTION_ICONS[s.id]} size={26} className="tile-icon" />
            <h3>{s.id === "towers" ? <a href={appPath("/towers")}>{s.title}</a> : s.title}</h3>
            <p>{s.description}</p>
            {s.views.length > 0 && <p className="sub">Case section – opened from a case.</p>}
          </article>
        ))}
      </div>
      {sampleMode && <SampleCases />}
      <div className="card-grid two">
        <article className="card" data-section="status">
          <h3>
            <Icon name="alert" /> Integration status
          </h3>
          <ul className="status-list">
            <li>
              <span className="badge badge-warning">Pending</span> Platform session : the browser
              holds no credential.
            </li>
            <li>
              <span className="badge badge-warning">Pending</span> UI decision contract (M-03): the server decides every
              action; refused actions show “Not permitted”.
            </li>
            <li>
              <span className="badge badge-warning">Pending</span> Map and boundary data: tower points on an
              empty offline map.
            </li>
            <li>
              <span className="badge badge-neutral">Development</span> Reports are not certified.
            </li>
          </ul>
        </article>
        <article className="card" data-section="recent-imports">
          <h3>
            <Icon name="clock" /> Recent tower import batches
          </h3>
          <CallStatus state={batches.state} />
          {items && items.length === 0 && <EmptyState>No import batches.</EmptyState>}
          {items && items.length > 0 && (
            <table className="data-table compact">
              <thead>
                <tr>
                  <th>Created</th>
                  <th>Status</th>
                  <th>Validate only</th>
                  <th>Rows</th>
                </tr>
              </thead>
              <tbody>
                {items.map((b) => (
                  <tr key={b.batch_id}>
                    <td>{text(b.created_at)}</td>
                    <td>
                      <span className={`badge ${b.status === "completed" ? "badge-success" : b.status === "awaiting_release" ? "badge-warning" : "badge-neutral"}`}>
                        {b.status === "awaiting_release" ? "PENDING REVIEW" : text(b.status)}
                      </span>
                    </td>
                    <td>{text(b.validate_only)}</td>
                    <td>{text(b.counts?.total)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
          <p>
            <a href={appPath("/towers")}>Open tower import &amp; master data</a>
          </p>
        </article>
      </div>
    </section>
  );
}
