/**
 * D3-07 Geographic search: POST /cases/{case}/locations/geo-search.
 * Circle (radius <= 50 km), bounding box or a user-drawn polygon (3-100 vertices, typed or
 * clicked on the map; the server checks shape and size); result towers | events;
 * offset paging where `page.next_cursor` is the next offset. Administrative areas need
 * boundary data (DR-17) and are not offered.
 */
import { useMemo, useState } from "react";

import { ANALYSIS_TIMEOUT_MS, type FetchLike } from "../../api/cdr-location/client";
import { casePrefix } from "../../api/cdr-location/request";
import { useApiCall } from "../../api/cdr-location/useApiCall";
import { CallStatus, EmptyState, FormProblem } from "../../components/cdr-location/ApiStatus";
import { asArray, asRecord, coords, text } from "../../components/cdr-location/format";
import { useActiveNumbers } from "../../components/cdr-location/activeNumbers";
import { EntityFields, PeriodFields, SafeForm, entityBody, entityProblem, periodBody, recentPeriod, type EntityDraft, type PeriodDraft } from "../../components/cdr-location/forms";
import { MapDataUnavailableNotice, PartialNotice, ServerNotices, ServingTowerNotice, TowerDataNotice } from "../../components/cdr-location/Notices";
import { LazyMapShell } from "../../components/cdr-location/map/LazyMapShell";
import type { MapOutline, MapPoint } from "../../components/cdr-location/map/MapShell";
import { OpenMapPanel, initialOpenMapState, type OpenMapState } from "../../components/cdr-location/map/OpenMapPanel";
import { Generated, ScreenFrame } from "./common";

export const MAX_RADIUS_M = 50_000;
export const MIN_VERTICES = 3;
export const MAX_VERTICES = 100;
const PAGE = 100;

type Area =
  | { type: "circle"; latitude: number; longitude: number; radius_m: number }
  | { type: "bbox"; min_lat: number; min_lon: number; max_lat: number; max_lon: number }
  | { type: "polygon"; points: Array<{ latitude: number; longitude: number }> };

export type VertexDraft = { lat: string; lon: string };

type AreaDraft = {
  type: "circle" | "bbox" | "polygon";
  lat: string;
  lon: string;
  radiusKm: string;
  minLat: string;
  minLon: string;
  maxLat: string;
  maxLon: string;
  vertices?: VertexDraft[];
};

function num(value: string, min: number, max: number): number | null {
  if (value.trim() === "") return null;
  const n = Number(value);
  return Number.isFinite(n) && n >= min && n <= max ? n : null;
}

export function areaOf(d: AreaDraft): { area: Area } | { problem: string } {
  if (d.type === "circle") {
    const lat = num(d.lat, -90, 90);
    const lon = num(d.lon, -180, 180);
    const km = num(d.radiusKm, 0, MAX_RADIUS_M / 1000);
    if (lat === null || lon === null) return { problem: "Enter a valid centre latitude and longitude." };
    if (km === null || km <= 0) return { problem: "The radius must be greater than 0 and at most 50 km." };
    return { area: { type: "circle", latitude: lat, longitude: lon, radius_m: Math.round(km * 1000) } };
  }
  if (d.type === "polygon") {
    const vertices = d.vertices ?? [];
    if (vertices.length < MIN_VERTICES || vertices.length > MAX_VERTICES) {
      return { problem: "A polygon needs between 3 and 100 vertices." };
    }
    const points: Array<{ latitude: number; longitude: number }> = [];
    for (const v of vertices) {
      const latitude = num(v.lat, -90, 90);
      const longitude = num(v.lon, -180, 180);
      if (latitude === null || longitude === null) return { problem: "Every vertex needs a valid latitude and longitude." };
      points.push({ latitude, longitude });
    }
    return { area: { type: "polygon", points } };
  }
  const minLat = num(d.minLat, -90, 90);
  const maxLat = num(d.maxLat, -90, 90);
  const minLon = num(d.minLon, -180, 180);
  const maxLon = num(d.maxLon, -180, 180);
  if (minLat === null || maxLat === null || minLon === null || maxLon === null) {
    return { problem: "Enter valid bounding-box coordinates." };
  }
  if (minLat >= maxLat || minLon >= maxLon) return { problem: "The box minimum must be below its maximum." };
  return { area: { type: "bbox", min_lat: minLat, min_lon: minLon, max_lat: maxLat, max_lon: maxLon } };
}

type Body = Record<string, unknown>;

/** A circle as a closed outline of 48 points around its centre (display only; the search sends the circle itself). */
export function circleOutline(lat: number, lon: number, radiusM: number, steps = 48): MapOutline {
  const dLat = radiusM / 111_320;
  const dLon = radiusM / (111_320 * Math.max(Math.cos((lat * Math.PI) / 180), 0.01));
  return Array.from({ length: steps }, (_, i) => {
    const a = (2 * Math.PI * i) / steps;
    return [lat + dLat * Math.sin(a), lon + dLon * Math.cos(a)] as [number, number];
  });
}

const fixed = (n: number) => n.toFixed(6);

export function GeoSearchScreen({ caseId, fetchImpl }: { caseId: string; fetchImpl?: FetchLike }) {
  const call = useApiCall<Array<Record<string, unknown>>>(fetchImpl, ANALYSIS_TIMEOUT_MS);
  const [draft, setDraft] = useState<AreaDraft>({ type: "circle", lat: "", lon: "", radiusKm: "", minLat: "", minLon: "", maxLat: "", maxLon: "" });
  const [result, setResult] = useState<"towers" | "events">("towers");
  const [entities, setEntities] = useState<EntityDraft[]>([]);
  const [period, setPeriod] = useState<PeriodDraft>(() => recentPeriod(365)); // the last 12 months until changed
  const [problem, setProblem] = useState<string | null>(null);
  const [openMap, setOpenMap] = useState<OpenMapState>(initialOpenMapState);
  const [cornerA, setCornerA] = useState<[number, number] | null>(null); // first click of a bounding box
  const active = useActiveNumbers(caseId);
  const [lastBody, setLastBody] = useState<Body | null>(null);
  const [offset, setOffset] = useState(0);
  const [shown, setShown] = useState<"towers" | "events">("towers");
  const set = (patch: Partial<AreaDraft>) => setDraft({ ...draft, ...patch });
  const vertices = draft.vertices ?? [];
  const setVertices = (next: VertexDraft[]) => setDraft((d) => ({ ...d, vertices: next }));
  const updateVertex = (index: number, patch: Partial<VertexDraft>) =>
    setVertices(vertices.map((v, i) => (i === index ? { ...v, ...patch } : v)));
  const addClickedVertex = (lat: number, lon: number) =>
    setDraft((d) => {
      const current = d.vertices ?? [];
      if (current.length >= MAX_VERTICES) return d;
      return { ...d, vertices: [...current, { lat: lat.toFixed(6), lon: lon.toFixed(6) }] };
    });
  // A click on the map: polygon = next corner, circle = centre (a 2 km radius is suggested when none is set), box = two opposite corners.
  const onMapClick = (lat: number, lon: number) => {
    if (draft.type === "polygon") return addClickedVertex(lat, lon);
    if (draft.type === "circle") {
      setDraft((d) => ({ ...d, lat: fixed(lat), lon: fixed(lon), radiusKm: d.radiusKm.trim() === "" ? "2" : d.radiusKm }));
      return undefined;
    }
    if (!cornerA) {
      setCornerA([lat, lon]);
      setDraft((d) => ({ ...d, minLat: "", minLon: "", maxLat: "", maxLon: "" }));
      return undefined;
    }
    setDraft((d) => ({
      ...d,
      minLat: fixed(Math.min(cornerA[0], lat)),
      maxLat: fixed(Math.max(cornerA[0], lat)),
      minLon: fixed(Math.min(cornerA[1], lon)),
      maxLon: fixed(Math.max(cornerA[1], lon)),
    }));
    setCornerA(null);
    return undefined;
  };
  const outline: MapOutline = useMemo(() => {
    if (draft.type === "polygon") {
      return vertices
        .filter((v) => v.lat.trim() !== "" && v.lon.trim() !== "")
        .map((v) => [Number(v.lat), Number(v.lon)] as [number, number])
        .filter(([a, b]) => Number.isFinite(a) && Number.isFinite(b));
    }
    const a = areaOf(draft);
    if ("problem" in a) return cornerA ? [cornerA] : [];
    if (a.area.type === "circle") return circleOutline(a.area.latitude, a.area.longitude, a.area.radius_m);
    if (a.area.type === "bbox") {
      const { min_lat: s, min_lon: w, max_lat: n, max_lon: e } = a.area;
      return [[s, w], [s, e], [n, e], [n, w]];
    }
    return [];
  }, [draft, vertices, cornerA]);
  const path = `${casePrefix(caseId)}/locations/geo-search`;

  const submit = () => {
    const p = periodBody(period);
    const a = areaOf(draft);
    const problemText = !p.ok ? p.problem : "problem" in a ? a.problem : entityProblem(entities, 0, 10);
    setProblem(problemText);
    if (!p.ok || problemText || "problem" in a) return;
    const body: Body = {
      time_from: p.time_from,
      time_to: p.time_to,
      area: a.area,
      result,
      entities: entityBody(entities),
      limit: PAGE,
      offset: 0,
    };
    setLastBody(body);
    setOffset(0);
    setShown(result);
    void call.run({ method: "POST", path, body });
  };

  const next = call.state.status === "success" ? call.state.envelope.page?.next_cursor ?? null : null;
  const goTo = (o: number) => {
    if (!lastBody) return;
    setOffset(o);
    void call.run({ method: "POST", path, body: { ...lastBody, offset: o } });
  };

  const items = call.state.status === "success" ? asArray<Record<string, unknown>>(call.state.envelope.data) : null;
  const resultPoints: MapPoint[] = useMemo(
    () =>
      items && shown === "towers"
        ? items
            .map((t, i) => ({ id: `r${i}`, latitude: t.latitude, longitude: t.longitude }))
            .filter((p): p is MapPoint => typeof p.latitude === "number" && typeof p.longitude === "number")
        : [],
    [items, shown],
  );
  const meta = call.state.status === "success" ? call.state.envelope.meta : undefined;

  return (
    <ScreenFrame view="geo-search" caseId={caseId} title="Geographic search">
      <div className="geo-workspace">
        <SafeForm label="Geographic search" onSubmit={submit}>
          <fieldset>
            <legend>Area</legend>
            {(["circle", "bbox", "polygon"] as const).map((t) => (
              <label key={t} className="inline">
                <input
                  type="radio"
                  name="geo-area"
                  checked={draft.type === t}
                  onChange={() => {
                    setCornerA(null);
                    set({ type: t });
                  }}
                />{" "}
                {t === "circle" ? "Circle" : t === "bbox" ? "Bounding box" : "Drawn polygon"}
              </label>
            ))}
            <p className="hint" data-section="area-hint">
              {draft.type === "circle"
                ? "Click the map to set the centre, or type it. The radius can be at most 50 km."
                : draft.type === "bbox"
                  ? "Click two opposite corners on the map, or type them."
                  : "Click the map to add corners in order (3–100), or type them. The shape must not cross itself and may cover at most the area of a 50 km circle."}
            </p>
            {draft.type === "polygon" ? (
              <div className="polygon-fields" data-section="polygon">
                {vertices.map((v, index) => (
                  <div className="row" key={index}>
                    <label>
                      Vertex {index + 1} latitude
                      <input type="text" inputMode="decimal" value={v.lat} onChange={(e) => updateVertex(index, { lat: e.target.value })} />
                    </label>
                    <label>
                      Vertex {index + 1} longitude
                      <input type="text" inputMode="decimal" value={v.lon} onChange={(e) => updateVertex(index, { lon: e.target.value })} />
                    </label>
                    <button type="button" onClick={() => setVertices(vertices.filter((_, i) => i !== index))}>
                      Remove vertex {index + 1}
                    </button>
                  </div>
                ))}
                {vertices.length < MAX_VERTICES && (
                  <button type="button" onClick={() => setVertices([...vertices, { lat: "", lon: "" }])}>
                    Add vertex
                  </button>
                )}
                {vertices.length > 0 && (
                  <button type="button" onClick={() => setVertices([])}>
                    Clear vertices
                  </button>
                )}
                <p className="sub">Vertices: {vertices.length}</p>
              </div>
            ) : draft.type === "circle" ? (
              <div className="row">
                <label>
                  Centre latitude
                  <input type="text" inputMode="decimal" value={draft.lat} onChange={(e) => set({ lat: e.target.value })} />
                </label>
                <label>
                  Centre longitude
                  <input type="text" inputMode="decimal" value={draft.lon} onChange={(e) => set({ lon: e.target.value })} />
                </label>
                <label>
                  Radius (km, max 50)
                  <input type="text" inputMode="decimal" value={draft.radiusKm} onChange={(e) => set({ radiusKm: e.target.value })} />
                </label>
              </div>
            ) : (
              <div className="row">
                <label>
                  Min latitude
                  <input type="text" inputMode="decimal" value={draft.minLat} onChange={(e) => set({ minLat: e.target.value })} />
                </label>
                <label>
                  Min longitude
                  <input type="text" inputMode="decimal" value={draft.minLon} onChange={(e) => set({ minLon: e.target.value })} />
                </label>
                <label>
                  Max latitude
                  <input type="text" inputMode="decimal" value={draft.maxLat} onChange={(e) => set({ maxLat: e.target.value })} />
                </label>
                <label>
                  Max longitude
                  <input type="text" inputMode="decimal" value={draft.maxLon} onChange={(e) => set({ maxLon: e.target.value })} />
                </label>
              </div>
            )}
          </fieldset>
          <fieldset>
            <legend>Show</legend>
            {(["towers", "events"] as const).map((r) => (
              <label key={r} className="inline">
                <input type="radio" name="geo-result" checked={result === r} onChange={() => setResult(r)} />{" "}
                {r === "towers" ? "Towers in the area" : "Events at those towers"}
              </label>
            ))}
          </fieldset>
          <PeriodFields period={period} onChange={setPeriod} />
          <EntityFields
            entities={entities}
            onChange={setEntities}
            min={0}
            max={10}
            legend="Number or device"
            note="Only used for the events result."
            suggestions={active}
          />
          <FormProblem problem={problem} />
          <button type="submit">Search area</button>
        </SafeForm>
        <div className="map-main">
          <OpenMapPanel state={openMap} onChange={setOpenMap} />
          {!openMap.osm && <MapDataUnavailableNotice />}
          <LazyMapShell
            basemap={openMap.osm ? "osm" : "default"}
            openTowers={openMap.towers}
            outline={outline}
            onMapClick={onMapClick}
            points={resultPoints.length ? resultPoints : undefined}
            fit
            size="large"
          />
        </div>
      </div>
      <CallStatus state={call.state} />
      {meta && (
        <>
          <ServingTowerNotice />
          <ServerNotices meta={meta} />
          <Generated meta={meta} />
          <p>
            Towers in area: {text(meta.towers_in_area)} · total results: {text(meta.total)} · showing from offset {offset}
          </p>
          <PartialNotice partial={meta.partial} />
        </>
      )}
      {items && items.length === 0 && (
        <>
          <EmptyState>Nothing found in this area and period. Try a larger area or a longer period.</EmptyState>
          <TowerDataNotice />
        </>
      )}
      {items && items.length > 0 && shown === "towers" && (
        <table className="data-table">
          <caption>Tower versions in the area</caption>
          <thead>
            <tr>
              <th>Logical key</th>
              <th>Gen</th>
              <th>Site</th>
              <th>District</th>
              <th>Coordinates</th>
              <th>Verification</th>
            </tr>
          </thead>
          <tbody>
            {items.map((t, i) => (
              <tr key={i}>
                <td>{text(t.logical_key)}</td>
                <td>{text(t.network_generation)}</td>
                <td>{text(t.site_name)}</td>
                <td>{text(t.district)}</td>
                <td>{coords(t.latitude, t.longitude)}</td>
                <td>{text(t.verification_status)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
      {items && items.length > 0 && shown === "events" && (
        <table className="data-table">
          <caption>Events at towers in the area</caption>
          <thead>
            <tr>
              <th>Record</th>
              <th>Start</th>
              <th>Type</th>
              <th>Location status</th>
              <th>Serving tower (approx.)</th>
              <th>Source</th>
            </tr>
          </thead>
          <tbody>
            {items.map((e, i) => {
              const tower = asRecord(e.tower);
              const source = asRecord(e.source);
              return (
                <tr key={i}>
                  <td>
                    <code>{text(e.record_id)}</code>
                  </td>
                  <td>{text(e.event_start)}</td>
                  <td>{text(e.event_type)}</td>
                  <td>{text(e.location_status)}</td>
                  <td>
                    {text(tower.site_name)} <span className="sub">{text(tower.logical_key)}</span>
                  </td>
                  <td>
                    evidence {text(source.evidence_id)} · row {text(source.row_number)}
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      )}
      <div className="pager">
        {offset > 0 && (
          <button type="button" onClick={() => goTo(Math.max(0, offset - PAGE))}>
            Previous results
          </button>
        )}
        {next !== null && /^\d+$/.test(next) && (
          <button type="button" onClick={() => goTo(Number(next))}>
            Next results
          </button>
        )}
      </div>
    </ScreenFrame>
  );
}
