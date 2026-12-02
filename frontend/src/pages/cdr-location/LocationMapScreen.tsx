/**
 * D3-02 Map & Location: POST /cases/{case}/locations/map on the offline map shell, plus (on request, one identifier)
 * the subscriber timeline and movement of the same period. Only serving-tower sites are drawn - never a device
 * position - and nothing is drawn for a record without a located tower.
 */
import { useEffect, useMemo, useRef, useState } from "react";

import { ANALYSIS_TIMEOUT_MS, type FetchLike } from "../../api/cdr-location/client";
import { casePrefix } from "../../api/cdr-location/request";
import { useApiCall } from "../../api/cdr-location/useApiCall";
import { CallStatus, EmptyState, FormProblem } from "../../components/cdr-location/ApiStatus";
import { asArray, coords, counts, generatedAt, text, unlocatedReason } from "../../components/cdr-location/format";
import { EntityFields, PeriodFields, SafeForm, entityBody, entityProblem, periodBody, recentPeriod, type EntityDraft, type PeriodDraft } from "../../components/cdr-location/forms";
import { MovementSummary, type MovementLike } from "../../components/cdr-location/MovementSummary";
import { MapDataUnavailableNotice, PartialNotice, ServerNotices } from "../../components/cdr-location/Notices";
import { parseTowerKey, towerLabel } from "../../components/cdr-location/towerKey";
import { casePath } from "../../app/cdr-location/routes";
import { LazyMapShell } from "../../components/cdr-location/map/LazyMapShell";
import { OpenMapPanel, initialOpenMapState, type OpenMapState } from "../../components/cdr-location/map/OpenMapPanel";
import type { MapCoverage, MapEvent, MapLabel, MapPoint } from "../../components/cdr-location/map/MapShell";
import { CountTable, ScreenFrame } from "./common";

type MapTower = {
  tower_version_id: string;
  logical_key?: string;
  network_generation?: string;
  latitude?: number | null;
  longitude?: number | null;
  site_name?: string | null;
  district?: string | null;
  event_count?: number;
  first_seen?: string | null;
  last_seen?: string | null;
  coverage_radius_m?: number | null;
  radius_m?: number | null;
};
type MapSite = {
  latitude: number;
  longitude: number;
  site_name?: string | null;
  tower_version_ids?: string[];
  generations?: string[];
  event_count?: number;
};
type MapData = {
  towers?: MapTower[];
  sites?: MapSite[];
  unlocated?: Record<string, number>;
  records_considered?: number;
  partial?: boolean;
  map_data?: string;
};
type TimelineTower = { tower_version_id?: string; logical_key?: string; latitude?: number | null; longitude?: number | null; site_name?: string | null; district?: string | null };
type TimelineEvent = {
  record_id: string;
  event_type?: string;
  event_start?: string;
  event_end?: string | null;
  duration_seconds?: number | null;
  role?: string;
  location_status?: string;
  unlocated_reason?: string | null;
  network_generation?: string | null;
  tower?: TimelineTower | null;
  source?: { evidence_id?: string; row_number?: number; import_id?: string } | null;
};
type Movement = MovementLike & { stays?: Array<{ latitude?: number; longitude?: number; site_name?: string | null }>; notice?: string; limitations?: string[] };

const GENERATIONS = ["2G", "3G", "4G", "5G"] as const;
const LAYERS = [
  ["towers", "Tower markers"],
  ["labels", "Cell / LAC labels"],
  ["events", "Subscriber events"],
  ["trajectory", "Movement trajectory"],
  ["coverage", "Coverage areas"], // listed only when the tower data carries a coverage radius
] as const;
const AUTO_LOAD_DAYS = 365; // default period of the auto-loaded map (the API accepts at most 366 days)
type LayerKey = (typeof LAYERS)[number][0];

function siteId(site: MapSite): string {
  return `${site.latitude.toFixed(6)},${site.longitude.toFixed(6)}`;
}

const isNum = (v: unknown): v is number => typeof v === "number" && Number.isFinite(v);
const when = (iso?: string | null) => (iso ? iso.replace("T", " ") : "–");

/**
 * `autoLoad`: open with the last 12 months already entered and the tower map loaded (no identifier = all case records),
 * so the page is never an empty map. Off by default: the screen then waits for "Show towers".
 */
export function LocationMapScreen({ caseId, fetchImpl, autoLoad = false }: { caseId: string; fetchImpl?: FetchLike; autoLoad?: boolean }) {
  const call = useApiCall<MapData>(fetchImpl, ANALYSIS_TIMEOUT_MS);
  const eventsCall = useApiCall<TimelineEvent[]>(fetchImpl, ANALYSIS_TIMEOUT_MS);
  const moveCall = useApiCall<Movement>(fetchImpl, ANALYSIS_TIMEOUT_MS);
  const [openMap, setOpenMap] = useState<OpenMapState>(initialOpenMapState); // real map + local open tower file (build flags; real map is the start state with VITE_D3_OSM_DEFAULT=on)
  const [entities, setEntities] = useState<EntityDraft[]>([]);
  const [period, setPeriod] = useState<PeriodDraft>(() => (autoLoad ? recentPeriod(AUTO_LOAD_DAYS) : { from: "", to: "" }));
  const [generations, setGenerations] = useState<string[]>([]);
  const [problem, setProblem] = useState<string | null>(null);
  const [selected, setSelected] = useState<string | null>(null);
  const [selectedEvent, setSelectedEvent] = useState<string | null>(null);
  const [whyOpen, setWhyOpen] = useState(false); // the reasons records could not be placed
  const [towerFilter, setTowerFilter] = useState("");
  const [lacFilter, setLacFilter] = useState("");
  const [areaFilter, setAreaFilter] = useState("");
  const [layers, setLayers] = useState<Record<LayerKey, boolean>>({ towers: true, labels: true, events: true, trajectory: true, coverage: true });

  const validated = () => {
    const p = periodBody(period);
    const e = entityProblem(entities, 0, 10);
    const problemText = !p.ok ? p.problem : e;
    setProblem(problemText);
    return !p.ok || problemText ? null : p;
  };

  const submit = () => {
    const p = validated();
    if (!p) return;
    setSelected(null);
    setSelectedEvent(null);
    eventsCall.reset();
    moveCall.reset();
    void call.run({
      method: "POST",
      path: `${casePrefix(caseId)}/locations/map`,
      body: {
        time_from: p.time_from,
        time_to: p.time_to,
        entities: entityBody(entities),
        ...(generations.length ? { generations } : {}),
      },
    });
  };

  const autoLoaded = useRef(false);
  useEffect(() => {
    if (!autoLoad || autoLoaded.current) return;
    autoLoaded.current = true; // once, also under React StrictMode's double effect
    submit();
  }, []); // eslint-disable-line react-hooks/exhaustive-deps

  const loadEvents = () => {
    const p = validated();
    if (!p || entities.length !== 1) {
      if (p) setProblem("Enter exactly 1 identifier to show its events and movement.");
      return;
    }
    setSelectedEvent(null);
    const entity = entityBody(entities)[0];
    void eventsCall.run({
      method: "POST",
      path: `${casePrefix(caseId)}/locations/timeline`,
      body: { time_from: p.time_from, time_to: p.time_to, entity, limit: 500 },
    });
    void moveCall.run({
      method: "POST",
      path: `${casePrefix(caseId)}/locations/movement`,
      body: { time_from: p.time_from, time_to: p.time_to, entity },
    });
  };

  const data = call.state.status === "success" ? call.state.envelope.data : null;
  const allSites = useMemo(
    () => asArray<MapSite>(data?.sites).filter((s) => typeof s.latitude === "number" && typeof s.longitude === "number"),
    [data],
  );
  const towers = asArray<MapTower>(data?.towers);

  // Client-side filters over the returned data (the query itself is unchanged).
  const lacOptions = useMemo(
    () => [...new Set(towers.map((t) => parseTowerKey(t.logical_key)?.lac).filter((v): v is string => Boolean(v)))].sort(),
    [towers],
  );
  const areaOptions = useMemo(() => [...new Set(towers.map((t) => t.district).filter((v): v is string => Boolean(v)))].sort(), [towers]);
  const visibleTowerIds = useMemo(() => {
    const needle = towerFilter.trim().toLowerCase();
    const ids = new Set<string>();
    for (const t of towers) {
      const info = parseTowerKey(t.logical_key);
      const haystack = `${t.site_name ?? ""} ${info?.cell ?? ""} ${t.logical_key ?? ""}`.toLowerCase();
      if (needle && !haystack.includes(needle)) continue;
      if (lacFilter && info?.lac !== lacFilter) continue;
      if (areaFilter && t.district !== areaFilter) continue;
      ids.add(t.tower_version_id);
    }
    return ids;
  }, [towers, towerFilter, lacFilter, areaFilter]);
  const filtering = Boolean(towerFilter.trim() || lacFilter || areaFilter);
  const sites = useMemo(
    () => (filtering ? allSites.filter((s) => (s.tower_version_ids ?? []).some((id) => visibleTowerIds.has(id))) : allSites),
    [allSites, filtering, visibleTowerIds],
  );

  const points: MapPoint[] = useMemo(
    () => (layers.towers ? sites.map((s) => ({ id: siteId(s), latitude: s.latitude, longitude: s.longitude })) : []),
    [sites, layers.towers],
  );
  const labels: MapLabel[] = useMemo(() => {
    const out: MapLabel[] = [];
    if (layers.labels && layers.towers) {
      for (const s of sites) {
        const names = towers
          .filter((t) => (s.tower_version_ids ?? []).includes(t.tower_version_id))
          .map((t) => towerLabel(t.logical_key))
          .filter((v): v is string => Boolean(v));
        if (names.length) out.push({ id: `t-${siteId(s)}`, latitude: s.latitude, longitude: s.longitude, text: [...new Set(names)].slice(0, 2).join(" | "), kind: "tower" });
      }
    }
    return out;
  }, [sites, towers, layers.labels, layers.towers]);

  const timeline = eventsCall.state.status === "success" ? asArray<TimelineEvent>(eventsCall.state.envelope.data) : null;
  const movement = moveCall.state.status === "success" ? moveCall.state.envelope.data : null;
  const located = (timeline ?? []).filter((e) => e.location_status === "located" && isNum(e.tower?.latitude) && isNum(e.tower?.longitude));
  const unresolved = (timeline ?? []).filter((e) => !located.includes(e));
  const events: MapEvent[] | undefined = timeline
    ? layers.events ? located.map((e) => ({ id: e.record_id, latitude: e.tower?.latitude as number, longitude: e.tower?.longitude as number })) : []
    : undefined;
  const trajectory: Array<[number, number]> | undefined = movement
    ? layers.trajectory
      ? asArray<{ latitude?: number; longitude?: number }>(movement.stays)
          .filter((s) => isNum(s.latitude) && isNum(s.longitude))
          .map((s): [number, number] => [s.latitude as number, s.longitude as number])
      : []
    : undefined;
  const coverageData: MapCoverage[] = towers
    .map((t) => ({ id: t.tower_version_id, latitude: t.latitude, longitude: t.longitude, radiusM: t.coverage_radius_m ?? t.radius_m }))
    .filter((c): c is MapCoverage => isNum(c.latitude) && isNum(c.longitude) && isNum(c.radiusM) && c.radiusM > 0 && visibleTowerIds.has(c.id));
  const coverageAvailable = coverageData.length > 0;
  const coverage: MapCoverage[] | undefined = coverageAvailable ? (layers.coverage ? coverageData : []) : undefined;
  const stayLabels: MapLabel[] = trajectory && layers.trajectory
    ? asArray<{ latitude?: number; longitude?: number }>(movement?.stays)
        .filter((s) => isNum(s.latitude) && isNum(s.longitude))
        .map((s, i) => ({ id: `s-${i}`, latitude: s.latitude as number, longitude: s.longitude as number, text: String(i + 1), kind: "stay" as const }))
    : [];

  const siteName = (s: MapSite) =>
    [...new Set(towers.filter((t) => (s.tower_version_ids ?? []).includes(t.tower_version_id)).map((t) => towerLabel(t.logical_key)).filter((v): v is string => Boolean(v)))].slice(0, 2).join(" | ") || "–";
  const site = selected ? sites.find((s) => siteId(s) === selected) : undefined;
  const siteTowers = site ? towers.filter((t) => (site.tower_version_ids ?? []).includes(t.tower_version_id)) : [];
  const unlocated = counts(data?.unlocated).map(([k, n]): [string, number] => [unlocatedReason(k), n]);
  const unlocatedTotal = unlocated.reduce((sum, [, n]) => sum + n, 0);
  const detail = selectedEvent ? (timeline ?? []).find((e) => e.record_id === selectedEvent) : undefined;
  const oneIdentifier = entities.length === 1;
  const hasResults = Boolean(timeline || movement); // the side panel exists only for events / movement; no empty placeholder cards

  return (
    <ScreenFrame view="map" caseId={caseId} title="Tower map">
      {/* Only "map data unavailable" on the offline map (2026-11-18: the "Start here: Import towers" line was removed from this page;
          the "N not placed on the map - why?" button explains unplaced records). The approximate-location notice and the real-map label
          are part of the map itself (MapShell). */}
      {!openMap.osm && (
        <div className="notice-stack">
          <MapDataUnavailableNotice />
        </div>
      )}
      <CallStatus state={call.state} />
      <CallStatus state={eventsCall.state} />
      <CallStatus state={moveCall.state} />
      {call.state.status === "success" && (
        <div className="result-meta">
          {/* the server's own location notice repeats the one on the map; only its disclaimer is shown */}
          <ServerNotices meta={{ disclaimer: call.state.envelope.meta?.disclaimer }} />
          <PartialNotice partial={data?.partial} />
        </div>
      )}
      <div className={`map-workspace${hasResults ? "" : " no-results"}`}>
        <section className="panel map-filters" aria-label="Map filters">
          <SafeForm label="Location map query" onSubmit={submit}>
            <div className="filter-grid">
              <div className="filter-block">
                <EntityFields entities={entities} onChange={setEntities} min={0} max={10} legend="Number or device" />
              </div>
              <div className="filter-block">
                <PeriodFields period={period} onChange={setPeriod} />
              </div>
              <details className="filter-block filter-more">
                <summary>Filters and layers{filtering || generations.length ? " (active)" : ""}</summary>
              <fieldset className="filter-block">
                <legend>Tower, LAC and area (applied to the result)</legend>
                <label>
                  Tower
                  <input type="text" value={towerFilter} placeholder="site name or cell ID" onChange={(e) => setTowerFilter(e.target.value)} />
                </label>
                <label>
                  LAC
                  <select value={lacFilter} onChange={(e) => setLacFilter(e.target.value)} disabled={!lacOptions.length}>
                    <option value="">{lacOptions.length ? "Any" : "not in tower keys"}</option>
                    {lacOptions.map((l) => <option key={l} value={l}>{l}</option>)}
                  </select>
                </label>
                <label>
                  Geographic area
                  <select value={areaFilter} onChange={(e) => setAreaFilter(e.target.value)} disabled={!areaOptions.length}>
                    <option value="">{areaOptions.length ? "Any district" : "load towers first"}</option>
                    {areaOptions.map((a) => <option key={a} value={a}>{a}</option>)}
                  </select>
                </label>
              </fieldset>
              <fieldset className="filter-block">
                <legend>Generations (none = all)</legend>
                {GENERATIONS.map((g) => (
                  <label key={g} className="inline">
                    <input
                      type="checkbox"
                      checked={generations.includes(g)}
                      onChange={(e) => setGenerations(e.target.checked ? [...generations, g] : generations.filter((x) => x !== g))}
                    />{" "}
                    {g}
                  </label>
                ))}
              </fieldset>
              <fieldset className="filter-block">
                <legend>Map layers</legend>
                {LAYERS.filter(([key]) => key !== "coverage" || coverageAvailable).map(([key, label]) => (
                  <label key={key} className="inline">
                    <input type="checkbox" checked={layers[key]} onChange={(e) => setLayers({ ...layers, [key]: e.target.checked })} />{" "}
                    {label}
                  </label>
                ))}
              </fieldset>
              </details>
            </div>
            <FormProblem problem={problem} />
            <div className="form-actions">
              <button type="submit">Show towers</button>
              <button type="button" onClick={loadEvents} disabled={call.state.status !== "success" || !oneIdentifier} title="Needs exactly one identifier and a loaded map">
                Show events and movement
              </button>
              {filtering && <span className="hint">Showing {sites.length} of {allSites.length} sites.</span>}
            </div>
          </SafeForm>
        </section>
        <div className="map-main">
          <div className="map-toolbar">
            {data ? (
              <p className="map-summary">
                <strong>{sites.length}</strong> tower site{sites.length === 1 ? "" : "s"} · <strong>{text(data.records_considered)}</strong> records ·{" "}
                {unlocatedTotal > 0 ? (
                  <button type="button" className="link-button" aria-expanded={whyOpen} onClick={() => setWhyOpen(!whyOpen)}>
                    <strong>{unlocatedTotal}</strong> not placed on the map – why?
                  </button>
                ) : (
                  "all placed"
                )}
                {call.state.status === "success" && <> · <span className="generated">Generated at {generatedAt(call.state.envelope.meta?.generated_at)}.</span></>}
              </p>
            ) : (
              <span />
            )}
            <OpenMapPanel state={openMap} onChange={setOpenMap} showFile={false} />
          </div>
          {whyOpen && unlocated.length > 0 && (
            <ul className="unlocated-reasons" aria-label="Records not placed on the map">
              {unlocated.map(([reason, n]) => <li key={reason}><strong>{n}</strong> record{n === 1 ? "" : "s"}: {reason}</li>)}
            </ul>
          )}
          <LazyMapShell
            basemap={openMap.osm ? "osm" : "default"}
            openTowers={openMap.towers}
            points={points}
            onSelect={setSelected}
            events={events}
            selectedEventId={selectedEvent}
            onSelectEvent={setSelectedEvent}
            trajectory={trajectory}
            labels={[...labels, ...stayLabels]}
            coverage={coverage}
            fit
            focus={site ? { id: siteId(site), latitude: site.latitude, longitude: site.longitude } : null}
            size="large"
          />
          {site && (
            <p className="selected-line" data-section="selected-site-line">
              Selected: <strong>{siteName(site)}</strong>{site.site_name ? ` (${site.site_name})` : ""} · {coords(site.latitude, site.longitude)} · {text(site.event_count)} events ·{" "}
              <a href="#tower-sites">see in the table</a> · <button type="button" className="link-button" onClick={() => setSelected(null)}>Clear</button>
            </p>
          )}
        </div>
        {hasResults && (
        <aside className="results-panel" aria-label="Results">
          {timeline && (<>
          <section className="results-section" aria-label="Located events">
            <h3>Located events {timeline ? `(${located.length})` : ""}</h3>
            {!timeline ? (
              <p className="hint">Enter one identifier and choose “Show events and movement” to list its located events.</p>
            ) : located.length === 0 ? (
              <p className="hint">No located events for this identifier and period.</p>
            ) : (
              <ul className="event-list">
                {located.map((e) => (
                  <li key={e.record_id}>
                    <button type="button" className={selectedEvent === e.record_id ? "selected" : undefined} aria-pressed={selectedEvent === e.record_id} onClick={() => setSelectedEvent(e.record_id)}>
                      <span className="event-time">{when(e.event_start)}</span>
                      <span className="event-meta">{text(e.event_type)} · {text(e.tower?.site_name)}</span>
                    </button>
                  </li>
                ))}
              </ul>
            )}
          </section>
          <section className="results-section" aria-label="Selected event">
            <h3>Selected event</h3>
            {!detail ? (
              <p className="hint">Select an event on the map or in a list to see its details and source reference.</p>
            ) : (
              <dl className="facts event-detail" data-section="selected-event">
                <div className="fact"><dt>Event time</dt><dd>{when(detail.event_start)}</dd></div>
                <div className="fact"><dt>Type</dt><dd>{text(detail.event_type)} ({text(detail.role)})</dd></div>
                <div className="fact"><dt>Duration</dt><dd>{isNum(detail.duration_seconds) ? `${detail.duration_seconds} s` : "–"}</dd></div>
                <div className="fact"><dt>Location status</dt><dd>{text(detail.location_status)}{detail.unlocated_reason ? ` (${detail.unlocated_reason})` : ""}</dd></div>
                <div className="fact"><dt>Serving tower</dt><dd>{detail.tower ? `${text(detail.tower.site_name)} · ${towerLabel(detail.tower.logical_key) ?? text(detail.network_generation)}` : "none – not drawn"}</dd></div>
                <div className="fact"><dt>Tower position</dt><dd>{detail.tower ? coords(detail.tower.latitude, detail.tower.longitude) : "no coordinates"} (approximate site)</dd></div>
                <div className="fact"><dt>Source file / row</dt><dd>{detail.source ? `${text(detail.source.evidence_id)} · row ${text(detail.source.row_number)}` : "no source reference returned"}</dd></div>
                <div className="fact"><dt>Evidence status</dt><dd>{detail.source?.evidence_id ? "Linked to source evidence (not verified on this screen)" : "No evidence link returned"}</dd></div>
                <div className="fact"><dt>Trail</dt><dd><a href={casePath(caseId, "custody")}>Chain of custody</a> · <a href={casePath(caseId, "evidence")}>Verify evidence</a></dd></div>
              </dl>
            )}
          </section>
          </>)}
          <section className="results-section" aria-label="Unresolved events">
            <h3>{`Unresolved events (${unresolved.length})`}</h3>
            {timeline && unresolved.length === 0 && <p className="hint">Every event of this identifier has a located tower.</p>}
            {unresolved.length > 0 && (
              <ul className="event-list">
                {unresolved.map((e) => (
                  <li key={e.record_id}>
                    <button type="button" className={selectedEvent === e.record_id ? "selected unresolved" : "unresolved"} onClick={() => setSelectedEvent(e.record_id)}>
                      <span className="event-time">{when(e.event_start)}</span>
                      <span className="event-meta">{text(e.event_type)} · not drawn: {text(e.unlocated_reason ?? e.location_status)}</span>
                    </button>
                  </li>
                ))}
              </ul>
            )}
            {data && (unlocated.length > 0 ? (
              <CountTable caption="Records without a location, by reason (not drawn)" data={unlocated} />
            ) : (
              <p className="hint">No unlocated records reported.</p>
            ))}
          </section>
          {movement && (
            <section className="results-section" aria-label="Movement summary">
              <h3>Movement summary</h3>
              <MovementSummary data={movement} />
              <p className="hint">{movement.notice ?? "Sequence of serving-tower sites – not a travelled route."}</p>
            </section>
          )}
        </aside>
        )}
      </div>
      {data &&
        (sites.length === 0 ? (
          <EmptyState>No located tower sites for this query.</EmptyState>
        ) : (
          <section className="panel" aria-label="Tower sites" id="tower-sites">
            <div className="table-scroll">
              <table className="data-table">
                <caption>Serving-tower sites (approximate)</caption>
                <thead>
                  <tr>
                    <th>Tower</th>
                    <th>Site</th>
                    <th>Coordinates</th>
                    <th>Generations</th>
                    <th>Events</th>
                    <th />
                  </tr>
                </thead>
                <tbody>
                  {sites.map((s) => (
                    <tr key={siteId(s)} className={selected === siteId(s) ? "selected" : undefined} onClick={() => setSelected(siteId(s))}>
                      <td>{siteName(s)}</td>
                      <td>{text(s.site_name)}</td>
                      <td>{coords(s.latitude, s.longitude)}</td>
                      <td>{(s.generations ?? []).join(", ") || "–"}</td>
                      <td>{text(s.event_count)}</td>
                      <td>
                        <button type="button" onClick={(e) => { e.stopPropagation(); setSelected(siteId(s)); }}>
                          Details
                        </button>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </section>
        ))}
      {site && (
        <section className="panel" aria-label="Selected site">
          <h3>Selected site: {text(site.site_name)}</h3>
          <p>
            {coords(site.latitude, site.longitude)} · events {text(site.event_count)} · approximate serving-tower
            site, not a device position.
          </p>
          <div className="table-scroll">
            <table className="data-table">
              <thead>
                <tr>
                  <th>Logical key</th>
                  <th>Gen</th>
                  <th>District</th>
                  <th>Events</th>
                  <th>First seen</th>
                  <th>Last seen</th>
                </tr>
              </thead>
              <tbody>
                {siteTowers.map((t) => (
                  <tr key={t.tower_version_id}>
                    <td>{text(t.logical_key)}</td>
                    <td>{text(t.network_generation)}</td>
                    <td>{text(t.district)}</td>
                    <td>{text(t.event_count)}</td>
                    <td>{text(t.first_seen)}</td>
                    <td>{text(t.last_seen)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </section>
      )}
    </ScreenFrame>
  );
}
