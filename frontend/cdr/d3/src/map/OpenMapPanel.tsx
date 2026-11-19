import { useState } from "react";

import { OPEN_TOWER_DETAIL, openMapEnabled, osmByDefault, parseOpenCellCsv, profileMccs, readOpenTowerFile, type OpenTower, type OpenTowerParse } from "./openMap";

export type OpenMapState = { osm: boolean; towers: OpenTower[] };
export const OPEN_MAP_OFF: OpenMapState = { osm: false, towers: [] };

/** Starting state of the map screen: the real map when the build says so (VITE_D3_OSM_DEFAULT=on), else the offline grid. */
export function initialOpenMapState(): OpenMapState {
  return { osm: osmByDefault(), towers: [] };
}

/** Controls for the opt-in real base map and the local open-tower file. Renders nothing unless the build enables it. */
export function OpenMapPanel({ state, onChange, showFile = true }: { state: OpenMapState; onChange: (next: OpenMapState) => void; showFile?: boolean }) {
  const [info, setInfo] = useState<OpenTowerParse | null>(null);
  const [problem, setProblem] = useState("");
  if (!openMapEnabled()) return null;
  const mccs = profileMccs();

  const choose = async (file: File | undefined) => {
    setProblem("");
    if (!file) return;
    try {
      const parsed = parseOpenCellCsv(await readOpenTowerFile(file), mccs);
      setInfo(parsed);
      if (parsed.kept === 0) setProblem(`No usable rows${mccs ? " for MCC 404/405" : ""} in this file (expected OpenCellID columns radio,mcc,net,area,cell,unit,lon,lat,...).`);
      onChange({ ...state, towers: parsed.towers });
    } catch (error) {
      setInfo(null);
      setProblem(error instanceof Error ? error.message : "The file could not be read.");
    }
  };

  return (
    <div className="open-map-panel" data-panel="open-map">
      <label>
        <input type="checkbox" checked={state.osm} onChange={(e) => onChange({ ...state, osm: e.target.checked })} /> Real map (OpenStreetMap, needs internet)
      </label>
      {showFile && (
      <details className="open-map-advanced" open={state.towers.length > 0 || Boolean(problem)}>
        <summary>Open tower file (advanced)</summary>
        <label>
          OpenCellID CSV or .csv.gz, local
          <input type="file" accept=".csv,.gz,text/csv" onChange={(e) => void choose(e.target.files?.[0])} />
        </label>
        {state.towers.length > 0 && (
          <button type="button" onClick={() => { setInfo(null); onChange({ ...state, towers: [] }); }}>Remove open towers</button>
        )}
        {info && info.kept > 0 && (
          <p className="hint" data-open-towers={info.kept}>
            {info.kept} open tower{info.kept === 1 ? "" : "s"} shown{mccs ? " (MCC 404/405 only)" : ""}; {info.skipped} row{info.skipped === 1 ? "" : "s"} skipped
            {info.capped ? "; the file has more rows than the display limit" : ""}. The file is read in this browser only and is not uploaded.
          </p>
        )}
        {problem && <p role="alert" className="form-problem">{problem}</p>}
        <p className="hint">{OPEN_TOWER_DETAIL}</p>
      </details>
      )}
    </div>
  );
}
