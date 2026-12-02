import { screen } from "@testing-library/react";
import { expect } from "vitest";

import { describePostScreen } from "../../test/cdr-location/postScreenSuite";
import { envelope, IDENTIFIERS, LOCATION_META } from "../../test/cdr-location/mockApi";
import { SummaryScreen } from "./SummaryScreen";

const DATA = {
  case_id: "SAMPLE-CASE-001",
  period: { from: "2026-01-01T00:00:00+05:45", to: "2026-01-02T00:00:00+05:45" },
  observed: {
    records: 12,
    by_event_type: { voice: 8, sms: 4 },
    first_event: "2026-01-01T08:00:00+05:45",
    last_event: "2026-01-01T20:00:00+05:45",
    location_status: { located: 10, unlocated: 2 },
    towers_seen: 3,
  },
  derived: {
    per_entity: [
      {
        entity_index: 0,
        records: 12,
        located_for_entity: 10,
        first_located: "2026-01-01T08:00:00+05:45",
        last_located: "2026-01-01T20:00:00+05:45",
        top_sites: [{ site_key: "k1", event_count: 6, site_name: "SAMPLE Site A", record_ids: ["REC-1"] }],
      },
    ],
    common_towers: "not_permitted",
    anomalies: [{ rule_id: "DQ-01", count: 2 }],
  },
  system_warnings: ["Some records could not be located (see location_status)."],
  rule_versions: { location: "d3-location-v1" },
  data_limitations: ["Map/boundary data unavailable (DR-17).", "Indicator thresholds pending."],
};

describePostScreen({
  name: "SummaryScreen",
  render: (fetchImpl) => <SummaryScreen caseId="SAMPLE-CASE-001" fetchImpl={fetchImpl} />,
  path: /^\/api\/cdr\/cases\/SAMPLE-CASE-001\/summary$/,
  identifiers: [IDENTIFIERS[0], IDENTIFIERS[1]],
  submit: "Build summary",
  success: envelope(DATA, LOCATION_META),
  assertSuccess: (container) => {
    const sections = ["observed", "derived", "system_warnings", "data_limitations"];
    for (const name of sections) {
      expect(container.querySelector(`[data-section='${name}'] h3`)).not.toBeNull();
    }
    expect(container.querySelector("[data-section='observed']")?.textContent).toContain("Observed");
    expect(container.querySelector("[data-section='derived']")?.textContent).toContain("not conclusions");
    expect(container.querySelector("[data-section='analyst_notes']")).toBeNull();
    expect(screen.queryByRole("button", { name: /finalis/i })).toBeNull();
    expect(container.querySelector("[data-section='derived']")?.textContent).toContain("Not permitted");
    expect(container.querySelector("[data-section='data_limitations']")?.textContent).toContain("Map/boundary data unavailable");
    expect(container.querySelector("[data-section='data_limitations']")?.textContent).not.toContain("DR-17"); // internal decision codes are not shown
    expect(screen.getByText("SAMPLE Site A")).toBeTruthy();
  },
  empty: envelope(
    { ...DATA, observed: { records: 0, by_event_type: {}, location_status: {}, towers_seen: 0 }, derived: { per_entity: [] } },
    LOCATION_META,
  ),
  emptyText: /No records for these identifiers/,
  notices: ["serving-tower", "indicator"],
});
