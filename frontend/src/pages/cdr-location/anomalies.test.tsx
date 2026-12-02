import { screen } from "@testing-library/react";
import { expect } from "vitest";

import { describePostScreen } from "../../test/cdr-location/postScreenSuite";
import { envelope, IDENTIFIERS, LOCATION_META } from "../../test/cdr-location/mockApi";
import { AnomaliesScreen } from "./AnomaliesScreen";

const RULES = {
  "DQ-01": "Record without usable cell data (no cell or raw-only values)",
  "DQ-02": "Canonical cell without a tower version valid at the event time",
};
const PENDING = {
  "LA-01": "Impossible travel (needs a minimum plausible distance and a speed threshold - DR-18 PENDING)",
  "LA-02": "Rapid tower change (needs thresholds - DR-18 PENDING)",
};
const DATA = {
  findings: [
    {
      rule_id: "DQ-02",
      rule_version: "d3-location-v1",
      category: "data_quality",
      description: RULES["DQ-02"],
      count: 2,
      record_ids: ["REC-4", "REC-8"],
      explanation: "Deterministic data-quality check; it describes the data, not a person.",
    },
  ],
  rules_evaluated: RULES,
  rules_pending: PENDING,
  records_considered: 20,
  partial: false,
  notice: "No severity or confidence is assigned (not approved).",
};

describePostScreen({
  name: "AnomaliesScreen",
  render: (fetchImpl) => <AnomaliesScreen caseId="SAMPLE-CASE-001" fetchImpl={fetchImpl} />,
  path: /^\/api\/cdr\/cases\/SAMPLE-CASE-001\/analysis\/anomalies$/,
  identifiers: [IDENTIFIERS[0]],
  submit: "Run anomaly checks",
  success: envelope(DATA, LOCATION_META),
  assertSuccess: (container) => {
    expect(screen.getByText("REC-8")).toBeTruthy(); // the ids sit under "Show the record ids"
    // the checks are named in words; the thresholds note is part of "How this was checked"
    expect(container.querySelector("[data-section='rules-pending']")?.textContent).toContain("Impossible travel");
    expect(container.querySelector("[data-section='rules-pending']")?.textContent).not.toMatch(/PENDING|DR-18/);
    expect(container.querySelector("[data-section='how-checked'] [data-notice='thresholds-pending']")).not.toBeNull();
    expect(container.querySelector("[data-notice='indicator']")).not.toBeNull(); // with the result
    expect(container.querySelector("[data-section='anomaly-summary']")?.textContent).toMatch(/1 finding · 20 records checked · 2 rules ran · 2 movement checks not run/);
    expect(container.querySelector("[data-section='stats']")).toBeNull();
    expect(container.querySelector(".finding details.why")).not.toBeNull();
    expect(container.textContent).toContain("location-v1");
    expect(container.textContent).not.toContain("d3-location-v1"); // internal module prefix is not shown
    const labels = Array.from(container.querySelectorAll("th, dt, .chip")).map((n) => n.textContent ?? "");
    expect(labels.some((h) => /severity|confidence|score/i.test(h))).toBe(false); // none is approved, none is shown
  },
  empty: envelope({ ...DATA, findings: [] }, LOCATION_META),
  emptyText: /No data-quality findings/,
  notices: [],
});
