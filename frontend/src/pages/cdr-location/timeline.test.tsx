import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";

import { describePostScreen } from "../../test/cdr-location/postScreenSuite";
import { envelope, fillIdentifiers, fillPeriod, IDENTIFIERS, LOCATION_META, mockApi } from "../../test/cdr-location/mockApi";
import { TimelineScreen } from "./TimelineScreen";

const PATH = /^\/api\/cdr\/cases\/SAMPLE-CASE-001\/locations\/timeline$/;

const EVENTS = [
  {
    record_id: "REC-0001",
    event_type: "voice",
    event_start: "2026-01-01T08:00:00+05:45",
    event_end: null,
    duration_seconds: 60,
    role: "a_party",
    attribution: "a_party",
    location_status: "located",
    unlocated_reason: null,
    network_generation: "4G",
    tower: { tower_version_id: "t1", logical_key: "4G|429|01|1|2", site_name: "SAMPLE Site Alpha" },
    area_code_mismatch: true,
    counterparts: [{ role: "b_party", kind: "msisdn", value: "98XXXXX123" }],
    source: { evidence_id: "EV-1", row_number: 17, import_id: "IMP-1" },
  },
  {
    record_id: "REC-0002",
    event_type: "sms",
    event_start: "2026-01-01T09:00:00+05:45",
    location_status: "unlocated",
    unlocated_reason: "no_tower_match",
    tower: null,
    counterparts: [{ role: "b_party", kind: "msisdn", value: "9841999999" }],
    source: { evidence_id: "EV-1", row_number: 18, import_id: "IMP-1" },
  },
];

describePostScreen({
  name: "TimelineScreen",
  render: (fetchImpl) => <TimelineScreen caseId="SAMPLE-CASE-001" fetchImpl={fetchImpl} />,
  path: PATH,
  identifiers: [IDENTIFIERS[0]],
  submit: "Show timeline",
  success: envelope(
    EVENTS,
    { ...LOCATION_META, location_status_counts: { located: 1, unlocated: 1 }, consistency: "snapshot" },
    { limit: 100, next_cursor: "CUR-2" },
  ),
  assertSuccess: (container) => {
    expect(screen.queryByText("REC-0001")).toBeNull(); // the long record id lives in the details panel, not in the row
    fireEvent.click(screen.getAllByRole("row")[1]);
    expect(screen.getAllByText("REC-0001").length).toBeGreaterThan(0);
    expect(screen.getByText("tower not found in the tower file")).toBeTruthy();
    expect(screen.getByText("area code mismatch")).toBeTruthy();
    expect(screen.getByText("98XXXXX123")).toBeTruthy();
    // An unmasked counterpart is never displayed.
    expect(container.textContent).not.toContain("9841999999");
    expect(container.textContent).toContain("EV-1 · row 17");
    // one summary line instead of a row of tiles, and the notice that qualifies a location result comes with the result
    expect(container.querySelector("[data-section='timeline-summary']")?.textContent).toMatch(/2 events on this page/);
    expect(container.querySelector("[data-section='stats']")).toBeNull();
    expect(container.querySelector("[data-notice='serving-tower']")).not.toBeNull();
    expect(container.querySelector("[data-notice='server']")).toBeNull(); // the server's location notice repeats the one shown with the result
  },
  empty: envelope([], LOCATION_META, { limit: 100, next_cursor: null }),
  emptyText: /No events for this identifier/,
  notices: [],
});

describe("TimelineScreen paging and validation", () => {
  afterEach(cleanup);

  it("requests the next page with the same body plus the cursor (still POST)", async () => {
    const api = mockApi([
      { match: PATH, method: "POST", body: envelope(EVENTS, LOCATION_META, { limit: 100, next_cursor: "CUR-2" }) },
    ]);
    render(<TimelineScreen caseId="SAMPLE-CASE-001" fetchImpl={api.fetchImpl} />);
    fillPeriod();
    fillIdentifiers([IDENTIFIERS[0]]);
    fireEvent.click(screen.getByLabelText(/SMS/));
    fireEvent.click(screen.getByRole("button", { name: "Show timeline" }));
    fireEvent.click(await screen.findByRole("button", { name: "Next page" }));
    await waitFor(() => expect(api.calls).toHaveLength(2));
    const first = JSON.parse(api.calls[0].body ?? "{}");
    const second = JSON.parse(api.calls[1].body ?? "{}");
    expect(first.event_types).toEqual(["sms"]);
    expect(first.entity).toEqual({ kind: "msisdn", value: IDENTIFIERS[0] });
    expect(first.unmask).toBeUndefined();
    expect(first.time_from).toMatch(/^2026-01-01T00:00:00[+-]\d{2}:\d{2}$/);
    expect(second.cursor).toBe("CUR-2");
    expect(second.entity).toEqual(first.entity);
    expect(api.calls[1].url).not.toContain("CUR-2");
  });

  it("validates the form without calling the API (fixed text, value not repeated)", () => {
    const api = mockApi([]);
    const { container } = render(<TimelineScreen caseId="SAMPLE-CASE-001" fetchImpl={api.fetchImpl} />);
    // the period starts on the last 12 months; clearing it is refused
    fireEvent.change(screen.getByLabelText("From"), { target: { value: "" } });
    fireEvent.click(screen.getByRole("button", { name: "Show timeline" }));
    expect(screen.getByText("Enter a valid period (from and to).")).toBeTruthy();
    fillPeriod();
    fireEvent.click(screen.getByRole("button", { name: "Show timeline" }));
    expect(screen.getByText(/Every identifier field must be filled in/)).toBeTruthy();
    expect(api.calls).toHaveLength(0);
    // Identifier inputs have no name: a native submission could never carry them.
    expect(container.querySelectorAll("input[type='text'][name]").length).toBe(0);
  });
});
