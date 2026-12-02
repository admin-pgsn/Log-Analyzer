import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";

import { describePostScreen } from "../../test/cdr-location/postScreenSuite";
import { envelope, fillIdentifiers, fillPeriod, IDENTIFIERS, LOCATION_META, mockApi } from "../../test/cdr-location/mockApi";
import { areaOf, GeoSearchScreen } from "./GeoSearchScreen";

const PATH = /^\/api\/cdr\/cases\/SAMPLE-CASE-001\/locations\/geo-search$/;

const EVENTS = [
  {
    record_id: "REC-5",
    event_type: "data",
    event_start: "2026-01-01T11:00:00+05:45",
    location_status: "located",
    tower: { tower_version_id: "t1", logical_key: "4G|429|01|1|2", site_name: "SAMPLE Site A" },
    source: { evidence_id: "EV-2", row_number: 3 },
  },
];

const fillCircle = () => {
  fireEvent.change(screen.getByLabelText("Centre latitude"), { target: { value: "27.7" } });
  fireEvent.change(screen.getByLabelText("Centre longitude"), { target: { value: "85.3" } });
  fireEvent.change(screen.getByLabelText("Radius (km, max 50)"), { target: { value: "2.5" } });
  fireEvent.click(screen.getByLabelText(/Events at those towers/));
};

describePostScreen({
  name: "GeoSearchScreen",
  render: (fetchImpl) => <GeoSearchScreen caseId="SAMPLE-CASE-001" fetchImpl={fetchImpl} />,
  path: PATH,
  identifiers: [IDENTIFIERS[1]],
  fill: fillCircle,
  submit: "Search area",
  success: envelope(EVENTS, { ...LOCATION_META, towers_in_area: 4, total: 1, partial: false }, { limit: 100, next_cursor: null }),
  assertSuccess: (container) => {
    expect(screen.getByText("REC-5")).toBeTruthy();
    expect(container.textContent).toContain("Towers in area: 4");
    // the notice that qualifies a location result is shown with the result, not above the form
    expect(container.querySelector("[data-notice='serving-tower']")).not.toBeNull();
  },
  empty: envelope([], { ...LOCATION_META, towers_in_area: 0, total: 0 }, { limit: 100, next_cursor: null }),
  emptyText: /Nothing found in this area/,
  notices: ["map-data-unavailable"],
});

describe("GeoSearchScreen area and offset paging", () => {
  afterEach(cleanup);

  it("limits the circle radius to 50 km and validates the bounding box", () => {
    const base = { lat: "27.7", lon: "85.3", minLat: "", minLon: "", maxLat: "", maxLon: "" };
    expect(areaOf({ ...base, type: "circle", radiusKm: "50" })).toEqual({
      area: { type: "circle", latitude: 27.7, longitude: 85.3, radius_m: 50000 },
    });
    expect("problem" in areaOf({ ...base, type: "circle", radiusKm: "50.1" })).toBe(true);
    expect("problem" in areaOf({ ...base, type: "bbox", radiusKm: "", minLat: "28", maxLat: "27", minLon: "85", maxLon: "86" })).toBe(true);
  });

  it("uses page.next_cursor as the next offset for towers results", async () => {
    const towers = [{ tower_version_id: "t1", logical_key: "4G|1", network_generation: "4G", site_name: "SAMPLE Site A", latitude: 27.7, longitude: 85.3 }];
    const api = mockApi([
      { match: PATH, method: "POST", body: envelope(towers, { ...LOCATION_META, towers_in_area: 150, total: 150 }, { limit: 100, next_cursor: "100" }) },
    ]);
    render(<GeoSearchScreen caseId="SAMPLE-CASE-001" fetchImpl={api.fetchImpl} />);
    fillPeriod();
    fireEvent.click(screen.getByLabelText("Bounding box"));
    fireEvent.change(screen.getByLabelText("Min latitude"), { target: { value: "27" } });
    fireEvent.change(screen.getByLabelText("Min longitude"), { target: { value: "85" } });
    fireEvent.change(screen.getByLabelText("Max latitude"), { target: { value: "28" } });
    fireEvent.change(screen.getByLabelText("Max longitude"), { target: { value: "86" } });
    fillIdentifiers([IDENTIFIERS[0]]);
    fireEvent.click(screen.getByRole("button", { name: "Search area" }));
    expect(await screen.findByText("SAMPLE Site A")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Next results" }));
    await waitFor(() => expect(api.calls).toHaveLength(2));
    const first = JSON.parse(api.calls[0].body ?? "{}");
    const second = JSON.parse(api.calls[1].body ?? "{}");
    expect(first.area).toEqual({ type: "bbox", min_lat: 27, min_lon: 85, max_lat: 28, max_lon: 86 });
    expect(first.result).toBe("towers");
    expect(first.offset).toBe(0);
    expect(second.offset).toBe(100);
  });
});
