/** Permanent notices required on every location / indicator view (plan section 13.1). */
import { appPath } from "../../app/cdr-location/routes"; // CDR-HOST: href must carry the /cdr-ui prefix

export function ApproximateLocationNotice() {
  return (
    <p className="notice notice-location" data-notice="approximate-location">
      Tower-based location is approximate: a tower site is not the device&apos;s position, and a
      tower association does not establish where a subscriber was.
    </p>
  );
}

export function IndicatorDisclaimer() {
  return (
    <p className="notice notice-indicator" data-notice="indicator">
      Common-tower, co-location and anomaly results are investigative indicators that need
      analyst review – they are not proof.
    </p>
  );
}

/** Phase 1: shown wherever tower positions are displayed (D3-02 … D3-09). */
export function ServingTowerNotice() {
  return (
    <p className="notice notice-location" data-notice="serving-tower">
      Tower-based location is approximate – serving-tower sites, not device positions.
    </p>
  );
}

/** DR-17: no base map, boundary or glyph data is approved; only tower points are drawn. */
export function MapDataUnavailableNotice() {
  return (
    <p className="notice notice-warning" data-notice="map-data-unavailable">
      Map data UNAVAILABLE: no base map, boundary or label data – tower/site points only.
    </p>
  );
}

/** DR-18: indicator thresholds are not approved. */
export function ThresholdsPendingNotice() {
  return (
    <p className="notice notice-warning" data-notice="thresholds-pending">
      No score, severity or confidence is calculated: the indicator thresholds have not been approved.
    </p>
  );
}

/** Results flagged `partial` by the API. */
export function PartialNotice({ partial }: { partial: unknown }) {
  if (partial !== true) return null;
  return (
    <p className="notice notice-warning" data-notice="partial">
      Partial result: a record limit was reached, so only part of the period is covered.
    </p>
  );
}

/** The `meta.notice` / `meta.disclaimer` texts from the API envelope, labelled as such. */
/** Internal reference codes (contract / decision ids, review state) are not shown to the investigator. */
export function plainNotice(value: string): string {
  return value
    .replace(/\s*\((?:[A-Z]{1,2}-\d+|[A-Z]\d)[^)]*\)/g, "")
    .replace(/\s*\([^()]*\b(?:DR|OPEN|IB)-\d+\b[^()]*\)/g, "")
    .replace(/\s*\b(?:DR|OPEN|IB)-\d+\b(?:\s+(?:PENDING|PROPOSED))?/g, "")
    .replace(/\s+(PROPOSED|PENDING)(?=[\s.)]|$)/g, "")
    .replace(/\s{2,}/g, " ")
    .trim();
}

export function ServerNotices({ meta }: { meta?: { notice?: unknown; disclaimer?: unknown } }) {
  const notice = typeof meta?.notice === "string" ? plainNotice(meta.notice) : null;
  const disclaimer = typeof meta?.disclaimer === "string" ? plainNotice(meta.disclaimer) : null;
  if (!notice && !disclaimer) return null;
  return (
    <div className="server-notices">
      {notice && (
        <p className="notice" data-notice="server">
          Notice: {notice}
        </p>
      )}
      {disclaimer && (
        <p className="notice notice-warning" data-notice="disclaimer">
          {disclaimer}
        </p>
      )}
    </div>
  );
}

/** Location results need imported tower master data (D3-01); links to the import page. */
export function TowerDataNotice() {
  return (
    <p className="notice" data-notice="tower-data">
      Locations are resolved from imported tower master data: without imported towers every record stays unlocated and
      map, movement and area results are empty. <a href={appPath("/towers")}>Start here: Import towers</a>
    </p>
  );
}
