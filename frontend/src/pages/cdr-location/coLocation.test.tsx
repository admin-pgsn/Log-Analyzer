import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";

import { describePostScreen } from "../../test/cdr-location/postScreenSuite";
import { envelope, fillIdentifiers, fillPeriod, IDENTIFIERS, LOCATION_META, mockApi } from "../../test/cdr-location/mockApi";
import { CoLocationScreen } from "./CoLocationScreen";

const PATH = /^\/api\/cdr\/cases\/SAMPLE-CASE-001\/analysis\/co-location$/;
const LIMITS = [
  "Events at the same cell/site within the chosen window are not proof of physical proximity, a meeting or communication.",
];
const DATA = {
  occasions: [
    {
      key: "27.700000,85.300000",
      match: "site",
      site: { latitude: 27.7, longitude: 85.3, site_name: "SAMPLE Site A" },
      a: { record_id: "REC-1", time: "2026-01-01T08:00:00+05:45", tower_version_id: "t1" },
      b: { record_id: "REC-7", time: "2026-01-01T08:04:00+05:45", tower_version_id: "t1" },
      delta_seconds: 240,
    },
  ],
  records_considered: 12,
  partial: false,
  parameters: { window_seconds: 600, match: "site" },
  rule_version: "d3-location-v1",
  limitations: LIMITS,
};
const fillWindow = () =>
  fireEvent.change(screen.getByLabelText(/Time window in seconds/), { target: { value: "600" } });

describePostScreen({
  name: "CoLocationScreen",
  render: (fetchImpl) => <CoLocationScreen caseId="SAMPLE-CASE-001" fetchImpl={fetchImpl} />,
  path: PATH,
  identifiers: [IDENTIFIERS[0], IDENTIFIERS[1]],
  fill: fillWindow,
  submit: "Find co-location occasions",
  success: envelope(DATA, LOCATION_META),
  assertSuccess: (container) => {
    expect(screen.getByText("REC-7")).toBeTruthy();
    expect(screen.getByText("4 min 0 s")).toBeTruthy();
    expect(screen.getByText(LIMITS[0])).toBeTruthy();
    expect(container.textContent).not.toMatch(/score:|confidence:/i);
    // the notices that qualify an indicator result come with the result; the thresholds note is folded into the limitations
    for (const n of ["indicator", "thresholds-pending", "serving-tower"]) expect(container.querySelector(`[data-notice='${n}']`)).not.toBeNull();
    expect(container.querySelector("[data-section='limits-fold'] [data-notice='thresholds-pending']")).not.toBeNull();
    expect(container.querySelector("[data-section='co-summary']")).not.toBeNull();
  },
  empty: envelope({ ...DATA, occasions: [] }, LOCATION_META),
  emptyText: /No co-location occasions/,
  notices: [],
});

describe("CoLocationScreen window", () => {
  afterEach(cleanup);

  it("has no default window and refuses to send without one", async () => {
    const api = mockApi([{ match: PATH, method: "POST", body: envelope(DATA, LOCATION_META) }]);
    render(<CoLocationScreen caseId="SAMPLE-CASE-001" fetchImpl={api.fetchImpl} />);
    const input = screen.getByLabelText(/Time window in seconds/) as HTMLInputElement;
    expect(input.value).toBe("");
    fillPeriod();
    fillIdentifiers([IDENTIFIERS[0], IDENTIFIERS[1]]);
    fireEvent.click(screen.getByRole("button", { name: "Find co-location occasions" }));
    expect(screen.getByText(/Enter the time window in seconds/)).toBeTruthy();
    expect(api.calls).toHaveLength(0);
    fireEvent.change(input, { target: { value: "90000" } });
    fireEvent.click(screen.getByRole("button", { name: "Find co-location occasions" }));
    expect(screen.getByText(/from 1 to 86400/)).toBeTruthy();
    fireEvent.change(input, { target: { value: "600" } });
    fireEvent.click(screen.getByRole("button", { name: "Find co-location occasions" }));
    await screen.findByText(/Generated at/);
    const body = JSON.parse(api.calls[0].body ?? "{}");
    expect(body.window_seconds).toBe(600);
    expect(body.entities).toHaveLength(2);
    expect(screen.queryByText("Add identifier")).toBeNull();
  });
});
