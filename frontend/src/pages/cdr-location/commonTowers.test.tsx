import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";

import { describePostScreen } from "../../test/cdr-location/postScreenSuite";
import { envelope, fillIdentifiers, fillPeriod, IDENTIFIERS, LOCATION_META, mockApi } from "../../test/cdr-location/mockApi";
import { CommonTowersScreen } from "./CommonTowersScreen";

const PATH = /^\/api\/cdr\/cases\/SAMPLE-CASE-001\/analysis\/common-towers$/;
const LIMITS = [
  "A shared serving tower or site shows that the identifiers used the same network cell or site in the period; it does not show that the people met or were together.",
];
const DATA = {
  results: [
    {
      key: "27.700000,85.300000",
      level: "site",
      tower: null,
      site: { latitude: 27.7, longitude: 85.3, site_name: "SAMPLE Site A" },
      entity_count: 2,
      per_entity: [
        {
          entity_index: 0,
          event_count: 3,
          first_seen: "2026-01-01T08:00:00+05:45",
          last_seen: "2026-01-01T09:00:00+05:45",
          record_ids: ["REC-1", "REC-2"],
        },
        {
          entity_index: 1,
          event_count: 1,
          first_seen: "2026-01-01T08:30:00+05:45",
          last_seen: "2026-01-01T08:30:00+05:45",
          record_ids: ["REC-9"],
        },
      ],
    },
  ],
  excluded_events: { unlocated: 2 },
  records_considered: 10,
  partial: true,
  rule_version: "d3-location-v1",
  limitations: LIMITS,
};

describePostScreen({
  name: "CommonTowersScreen",
  render: (fetchImpl) => <CommonTowersScreen caseId="SAMPLE-CASE-001" fetchImpl={fetchImpl} />,
  path: PATH,
  identifiers: [IDENTIFIERS[0], IDENTIFIERS[1]],
  submit: "Find common towers",
  success: envelope(DATA, LOCATION_META),
  assertSuccess: (container) => {
    expect(screen.getByText(LIMITS[0])).toBeTruthy();
    expect(screen.getByText("REC-9")).toBeTruthy();
    expect(screen.getByText("Identifier 2 (Phone number)")).toBeTruthy();
    expect(container.querySelector("[data-notice='partial']")).not.toBeNull();
    expect(container.querySelector("[data-notice='indicator']")).not.toBeNull(); // shown with the result
    expect(container.querySelector("[data-notice='serving-tower']")).not.toBeNull();
    expect(container.textContent).toContain("location-v1");
    expect(container.textContent).not.toContain("d3-location-v1"); // internal module prefix is not shown
  },
  empty: envelope({ ...DATA, results: [], partial: false }, LOCATION_META),
  emptyText: /No tower or site was shared/,
  notices: [],
});

describe("CommonTowersScreen limits", () => {
  afterEach(cleanup);

  it("requires 2–10 identifiers and sends the level", async () => {
    const api = mockApi([{ match: PATH, method: "POST", body: envelope({ results: [] }, LOCATION_META) }]);
    render(<CommonTowersScreen caseId="SAMPLE-CASE-001" fetchImpl={api.fetchImpl} />);
    fillPeriod();
    fillIdentifiers([IDENTIFIERS[0]]);
    fireEvent.click(screen.getByRole("button", { name: "Find common towers" }));
    expect(screen.getByText(/Every identifier field must be filled in/)).toBeTruthy();
    expect(api.calls).toHaveLength(0);
    fillIdentifiers([IDENTIFIERS[0], IDENTIFIERS[1]]);
    fireEvent.click(screen.getByLabelText(/^\s*cell/));
    fireEvent.click(screen.getByRole("button", { name: "Find common towers" }));
    await screen.findByText(/Generated at/);
    expect(JSON.parse(api.calls[0].body ?? "{}").level).toBe("cell");
    for (let i = 2; i < 10; i++) fireEvent.click(screen.getByText("Add identifier"));
    expect(screen.queryByText("Add identifier")).toBeNull();
  });
});

describe("CommonTowersScreen correlation graph", () => {
  afterEach(cleanup);

  it("draws identifiers linked to the shared sites from the API result, without identifier values", async () => {
    const api = mockApi([{ match: PATH, method: "POST", body: envelope(DATA, LOCATION_META) }]);
    const { container } = render(<CommonTowersScreen caseId="SAMPLE-CASE-001" fetchImpl={api.fetchImpl} />);
    fillPeriod();
    fillIdentifiers([IDENTIFIERS[0], IDENTIFIERS[1]]);
    fireEvent.click(screen.getByRole("button", { name: "Find common towers" }));
    await screen.findByText(/Generated at/);
    const graph = container.querySelector("[data-section='correlation-graph']");
    expect(graph).not.toBeNull();
    expect(graph?.querySelectorAll("circle.graph-entity")).toHaveLength(2);
    expect(graph?.querySelectorAll("rect.graph-site")).toHaveLength(1);
    const edges = Array.from(graph?.querySelectorAll("line.graph-edge") ?? []).map((e) => e.getAttribute("data-edge"));
    expect(edges).toEqual(["0:27.700000,85.300000", "1:27.700000,85.300000"]);
    expect(graph?.textContent).toContain("not contact or a meeting");
    for (const id of [IDENTIFIERS[0], IDENTIFIERS[1]]) expect(graph?.innerHTML).not.toContain(id);
  });

  it("draws no graph when nothing is shared", async () => {
    const api = mockApi([{ match: PATH, method: "POST", body: envelope({ ...DATA, results: [] }, LOCATION_META) }]);
    const { container } = render(<CommonTowersScreen caseId="SAMPLE-CASE-001" fetchImpl={api.fetchImpl} />);
    fillPeriod();
    fillIdentifiers([IDENTIFIERS[0], IDENTIFIERS[1]]);
    fireEvent.click(screen.getByRole("button", { name: "Find common towers" }));
    await screen.findByText(/No tower or site was shared/);
    expect(container.querySelector("[data-section='correlation-graph']")).toBeNull();
  });
});
