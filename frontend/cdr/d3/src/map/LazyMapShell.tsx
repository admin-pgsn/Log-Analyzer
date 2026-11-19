/**
 * N8: the MapLibre library (JavaScript, CSS and worker) is loaded only when a map screen renders
 * (D3-02 map, D3-07 geographic search). Other screens never download it. The fallback keeps the
 * approximate-location notice visible while the map chunk loads.
 */
import { lazy, Suspense } from "react";

import { ApproximateLocationNotice } from "../components/Notices";
import type { MapShellProps } from "./MapShell";

const MapShell = lazy(() => import("./MapShell").then((module) => ({ default: module.MapShell })));

export function LazyMapShell(props: MapShellProps) {
  return (
    <Suspense
      fallback={
        <section className="map-shell" data-map-status="loading">
          <ApproximateLocationNotice />
          <p className="map-status">Loading the offline map…</p>
        </section>
      }
    >
      <MapShell {...props} />
    </Suspense>
  );
}
