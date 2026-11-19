/**
 * Small visual parts for the analysis screens (co-location, timeline). Everything is drawn from values the API returned:
 * no node, site, time or evidence reference is ever created here. No base map: relative positions of tower sites only.
 */
import { useId } from "react";

export type ScatterSite = { id: string; latitude: number; longitude: number; label: string; count?: number };

const W = 640;
const H = 340;
const PAD = 54;

/** Equirectangular scaling of the sites into the drawing box (relative layout only). */
export function projectSites(sites: ScatterSite[], width = W, height = H, pad = PAD): Array<ScatterSite & { x: number; y: number }> {
  const ok = sites.filter((s) => Number.isFinite(s.latitude) && Number.isFinite(s.longitude));
  if (!ok.length) return [];
  const lats = ok.map((s) => s.latitude);
  const lons = ok.map((s) => s.longitude);
  const minLat = Math.min(...lats);
  const maxLat = Math.max(...lats);
  const minLon = Math.min(...lons);
  const maxLon = Math.max(...lons);
  const kx = Math.cos((((minLat + maxLat) / 2) * Math.PI) / 180);
  const spanX = Math.max((maxLon - minLon) * kx, 1e-6);
  const spanY = Math.max(maxLat - minLat, 1e-6);
  const scale = Math.min((width - 2 * pad) / spanX, (height - 2 * pad) / spanY);
  const single = ok.length === 1 || (spanX <= 1e-6 && spanY <= 1e-6);
  return ok.map((s) => ({
    ...s,
    x: single ? width / 2 : Math.round(pad + ((s.longitude - minLon) * kx * scale) + (width - 2 * pad - spanX * scale) / 2),
    y: single ? height / 2 : Math.round(height - pad - ((s.latitude - minLat) * scale) - (height - 2 * pad - spanY * scale) / 2),
  }));
}

/** Tower sites as points with labels (north up). */
export function SiteScatter({ sites, caption }: { sites: ScatterSite[]; caption: string }) {
  const titleId = useId();
  const pts = projectSites(sites);
  if (!pts.length) return <p className="hint">No located site to draw.</p>;
  return (
    <figure className="viz" data-viz="site-scatter">
      <svg viewBox={`0 0 ${W} ${H}`} role="img" aria-labelledby={titleId} className="viz-svg">
        <title id={titleId}>{caption}</title>
        <rect x="0" y="0" width={W} height={H} className="viz-bg" />
        <path d={`M${W - 34} 30 l6 14 h-12 z`} className="viz-north" />
        <text x={W - 34} y="58" textAnchor="middle" className="viz-axis">N</text>
        {pts.map((p) => (
          <g key={p.id}>
            <circle cx={p.x} cy={p.y} r={Math.min(18, 8 + (p.count ?? 1) * 2)} className="viz-site" />
            <text x={p.x} y={p.y - 16 - Math.min(10, (p.count ?? 1) * 2)} textAnchor="middle" className="viz-label">{p.label}</text>
          </g>
        ))}
      </svg>
      <figcaption className="hint">{caption} · no base map: relative positions of serving-tower sites, not device positions.</figcaption>
    </figure>
  );
}

export type OverlapRow = { key: string; a: string; b: string; delta?: number | null };

const OW = 760;
const OH = 150;
const OP = 36;

/** Two lanes (subject A, subject B) on one time axis; each occasion joins its A and B events. Times as returned. */
export function OverlapTimeline({ rows, labels }: { rows: OverlapRow[]; labels: [string, string] }) {
  const titleId = useId();
  const parsed = rows
    .map((r) => ({ ...r, ta: Date.parse(r.a), tb: Date.parse(r.b) }))
    .filter((r) => Number.isFinite(r.ta) && Number.isFinite(r.tb));
  if (!parsed.length) return <p className="hint">No overlap to draw.</p>;
  const all = parsed.flatMap((r) => [r.ta, r.tb]);
  const min = Math.min(...all);
  const max = Math.max(...all);
  const span = Math.max(max - min, 1);
  const x = (t: number) => Math.round(OP + ((t - min) / span) * (OW - 2 * OP));
  const fmt = (t: number) => new Date(t).toISOString().slice(0, 16).replace("T", " ") + " UTC";
  return (
    <figure className="viz" data-viz="overlap-timeline">
      <svg viewBox={`0 0 ${OW} ${OH}`} role="img" aria-labelledby={titleId} className="viz-svg">
        <title id={titleId}>Overlap timeline of the two subjects</title>
        <rect x="0" y="0" width={OW} height={OH} className="viz-bg" />
        <text x="8" y="48" className="viz-axis">{labels[0]}</text>
        <text x="8" y="108" className="viz-axis">{labels[1]}</text>
        <line x1={OP} x2={OW - OP} y1="52" y2="52" className="viz-lane" />
        <line x1={OP} x2={OW - OP} y1="104" y2="104" className="viz-lane" />
        {parsed.map((r, i) => (
          <g key={`${r.key}-${i}`}>
            <line x1={x(r.ta)} y1="52" x2={x(r.tb)} y2="104" className="viz-link" />
            <circle cx={x(r.ta)} cy="52" r="7" className="viz-a"><title>{`${labels[0]}: ${r.a}`}</title></circle>
            <circle cx={x(r.tb)} cy="104" r="7" className="viz-b"><title>{`${labels[1]}: ${r.b}`}</title></circle>
            {typeof r.delta === "number" && <text x={(x(r.ta) + x(r.tb)) / 2 + 8} y="82" className="viz-label">{`${r.delta} s apart`}</text>}
          </g>
        ))}
        <text x={OP} y={OH - 12} className="viz-axis">{fmt(min)}</text>
        <text x={OW - OP} y={OH - 12} textAnchor="end" className="viz-axis">{fmt(max)}</text>
      </svg>
      <figcaption className="hint">Each line joins one record of subject A with one record of subject B at the same site or cell.</figcaption>
    </figure>
  );
}

export type StripStop = { key: string; label: string; from: string; to: string; located: boolean; count: number };

/** Consecutive events at the same tower are one stop; an event without a located tower is its own stop, never guessed. */
export function towerStops(events: Array<{ record_id: string; event_start?: string; tower?: { site_name?: unknown; logical_key?: unknown } | null; location_status?: string }>): StripStop[] {
  const stops: StripStop[] = [];
  for (const e of events) {
    const located = e.location_status === "located" && !!e.tower;
    const key = located ? String(e.tower?.logical_key ?? e.tower?.site_name ?? "tower") : e.location_status === "not_attributed" || e.location_status === "attribution_unresolved" ? "not-attributed" : "unlocated";
    const label = located ? String(e.tower?.site_name ?? e.tower?.logical_key ?? "tower")
      : e.location_status === "not_attributed" || e.location_status === "attribution_unresolved" ? "not attributed" : "no location";
    const at = e.event_start ?? "";
    const last = stops[stops.length - 1];
    if (last && last.key === key && located) {
      last.to = at;
      last.count += 1;
    } else stops.push({ key, label, from: at, to: at, located, count: 1 });
  }
  return stops;
}

export function TowerStrip({ stops }: { stops: StripStop[] }) {
  if (!stops.length) return <p className="hint">No events to show.</p>;
  return (
    <ol className="tower-strip" aria-label="Tower movement strip">
      {stops.map((s, i) => (
        <li key={`${s.key}-${i}`} className={s.located ? "stop" : "stop stop-none"}>
          <span className="stop-name">{s.label}</span>
          <span className="stop-time">{s.from.replace("T", " ").slice(0, 16)}{s.to !== s.from ? ` – ${s.to.replace("T", " ").slice(11, 16)}` : ""}</span>
          <span className="stop-count">{s.count} event{s.count === 1 ? "" : "s"}</span>
        </li>
      ))}
    </ol>
  );
}
