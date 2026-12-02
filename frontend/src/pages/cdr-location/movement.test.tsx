import { screen } from "@testing-library/react";
import { expect } from "vitest";

import { describePostScreen } from "../../test/cdr-location/postScreenSuite";
import { envelope, IDENTIFIERS, LOCATION_META } from "../../test/cdr-location/mockApi";
import { MovementScreen } from "./MovementScreen";

const DATA = {
  stays: [
    {
      site_key: "27.700000,85.300000",
      latitude: 27.7,
      longitude: 85.3,
      site_name: "SAMPLE Site A",
      first_seen: "2026-01-01T08:00:00+05:45",
      last_seen: "2026-01-01T09:00:00+05:45",
      event_count: 3,
      record_ids: ["REC-1", "REC-2"],
      tower_version_ids: ["t1"],
    },
    {
      site_key: "27.800000,85.400000",
      latitude: 27.8,
      longitude: 85.4,
      site_name: "SAMPLE Site B",
      first_seen: "2026-01-01T10:00:00+05:45",
      last_seen: "2026-01-01T10:00:00+05:45",
      event_count: 1,
      record_ids: ["REC-3"],
      tower_version_ids: ["t2"],
    },
  ],
  segments: [
    {
      from_stay: 0,
      to_stay: 1,
      depart: "2026-01-01T09:00:00+05:45",
      arrive: "2026-01-01T10:00:00+05:45",
      elapsed_seconds: 3600,
      straight_line_distance_m: 14567,
      same_site: false,
      uncertain: true,
      events_without_location_between: { no_cell_data: 2 },
    },
  ],
  trailing_events_without_location: {},
  location_status_counts: { located: 4, unlocated: 2 },
  records_considered: 6,
  partial: false,
  notice: "Sequence of serving-tower sites - not a travelled route or a device position.",
  limitations: ["Distances are straight lines between serving-tower sites, not travelled distances."],
};

describePostScreen({
  name: "MovementScreen",
  render: (fetchImpl) => <MovementScreen caseId="SAMPLE-CASE-001" fetchImpl={fetchImpl} />,
  path: /^\/api\/cdr\/cases\/SAMPLE-CASE-001\/locations\/movement$/,
  identifiers: [IDENTIFIERS[2]],
  submit: "Show trajectory",
  success: envelope(DATA, LOCATION_META),
  assertSuccess: (container) => {
    expect(screen.getByText("SAMPLE Site B")).toBeTruthy();
    expect(screen.getByText("14.57 km (straight line)")).toBeTruthy();
    expect(screen.getByText("1 h 0 s")).toBeTruthy();
    expect(screen.getByText("UNCERTAIN")).toBeTruthy();
    expect(screen.getByText("no_cell_data: 2")).toBeTruthy();
    expect(container.textContent).toContain("Sequence of serving-tower sites – not a travelled route");
    // No speed is ever computed or displayed.
    expect(container.textContent).not.toMatch(/km\/h|m\/s|speed:/i);
    expect(container.querySelector("[data-section='limitations']")).not.toBeNull();
    // the notices that qualify a movement result are shown with the result
    expect(container.querySelector("[data-notice='route']")).not.toBeNull();
    expect(container.querySelector("[data-notice='serving-tower']")).not.toBeNull();
  },
  empty: envelope({ ...DATA, stays: [], segments: [] }, LOCATION_META),
  emptyText: /No located stays/,
  notices: [],
});
