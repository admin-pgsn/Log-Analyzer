import { describe, expect, it } from "vitest";

import { type ReadinessInput, assessReadiness, caseMismatchOf, groupIssues } from "../../lib/cdr-import/importReadiness";

const OK: ReadinessInput = {
  hasSource: true, missingRequired: [], duplicates: [], blocking: [], previewCurrent: true, previewStale: false,
  checked: 10, accepted: 10, rejected: 0, warnings: 0, timezoneUnresolved: 0, timezoneToConfirm: "Asia/Kolkata",
  processingNow: true, retry: false, caseMismatch: null,
};
const input = (over: Partial<ReadinessInput>): ReadinessInput => ({ ...OK, ...over });

describe("assessReadiness", () => {
  it("is ready only when nothing is wrong", () => {
    expect(assessReadiness(OK)).toMatchObject({ level: "ready", title: "Ready to import", reasons: [] });
  });

  it("is ready with warnings when rows pass but some are rejected or warned about", () => {
    const r = assessReadiness(input({ accepted: 7, rejected: 3, warnings: 4 }));
    expect(r.level).toBe("warning");
    expect(r.reasons.map((x) => x.short)).toEqual(["some rows rejected", "warnings"]);
  });

  it("is NOT ready when every checked row is rejected (the old green banner said ready here)", () => {
    const r = assessReadiness(input({ accepted: 0, rejected: 10, warnings: 20 }));
    expect(r.level).toBe("blocked");
    expect(r.reasons[0].short).toBe("0 importable rows");
    expect(r.reasons[0].text).toContain("10 of 10 rejected");
  });

  it("names the case mismatch and offers the switch only when the file's case is available", () => {
    const withSwitch = assessReadiness(input({ accepted: 0, rejected: 10, caseMismatch: { fileCase: "CASE001", importCase: "IN-UI-001", canSwitch: true } }));
    expect(withSwitch.reasons[0].text).toContain("case_id in the file (CASE001) differs from this import's case (IN-UI-001)");
    expect(withSwitch.reasons[0].action).toEqual({ id: "switch-case", label: "Switch to case CASE001" });
    const without = assessReadiness(input({ accepted: 0, rejected: 10, caseMismatch: { fileCase: "CASE001", importCase: "IN-UI-001", canSwitch: false } }));
    expect(without.reasons[0].action).toBeUndefined();
    expect(without.reasons[0].text).toContain("Rows of another case are never imported");
  });

  it("blocks when processing would fail for want of a confirmed timezone, with a confirm action", () => {
    const r = assessReadiness(input({ timezoneUnresolved: 10 }));
    expect(r.level).toBe("blocked");
    expect(r.reasons[0]).toMatchObject({ short: "timezone not confirmed", action: { id: "confirm-timezone", label: "Confirm Asia/Kolkata" } });
  });

  it("only warns about the timezone when the files will just be stored, and offers no action in a retry", () => {
    expect(assessReadiness(input({ timezoneUnresolved: 10, processingNow: false })).level).toBe("warning");
    const retry = assessReadiness(input({ timezoneUnresolved: 10, retry: true }));
    expect(retry.level).toBe("blocked");
    expect(retry.reasons[0].action).toBeUndefined();
    expect(retry.reasons[0].text).toContain("settings of the original import");
  });

  it("keeps the mapping rules: missing required fields, a column used twice, wrong-type values, a stale preview", () => {
    expect(assessReadiness(input({ missingRequired: ["a_party", "timestamp"] })).reasons[0].text)
      .toBe("Map a_party, timestamp before starting the import (shared CDR contract).");
    expect(assessReadiness(input({ duplicates: [["a_party", "b_party"]] })).reasons[0].short).toBe("a column is mapped twice");
    expect(assessReadiness(input({ blocking: ["duration: not whole numbers."] })).reasons[0].text).toContain("duration: not whole numbers.");
    const stale = assessReadiness(input({ previewStale: true, accepted: 0, rejected: 0 }));
    expect(stale.level).toBe("blocked");
    expect(stale.reasons).toHaveLength(1);  // numbers of an outdated preview are not judged
    expect(stale.reasons[0].short).toBe("preview out of date");
  });

  it("blocks when there is nothing to import from", () => {
    expect(assessReadiness(input({ hasSource: false })).reasons[0].short).toBe("no files");
  });
});

describe("caseMismatchOf", () => {
  const issues = [{ code: "CASE_ID_MISMATCH", value: "CASE001" }, { code: "IMEI_FORMAT", value: "X" }];
  it("returns the file's case only when every row was rejected", () => {
    expect(caseMismatchOf(issues, 0, 10)).toBe("CASE001");
    expect(caseMismatchOf(issues, 3, 7)).toBeNull();
    expect(caseMismatchOf(issues, 0, 0)).toBeNull();
    expect(caseMismatchOf([{ code: "IMEI_FORMAT", value: "X" }], 0, 10)).toBeNull();
  });
});

describe("groupIssues", () => {
  const row = (n: number, code: string, severity: "error" | "warning", field = "imei") =>
    ({ row: n, field, code, reason: `${code} reason`, severity });
  it("groups by rule, errors before warnings, bigger groups first, with the first examples", () => {
    const groups = groupIssues([
      row(2, "IMEI_FORMAT", "warning"), row(3, "IMEI_FORMAT", "warning"), row(4, "IMEI_FORMAT", "warning"), row(5, "IMEI_FORMAT", "warning"),
      row(2, "CASE_ID_MISMATCH", "error", "case_id"), row(3, "CASE_ID_MISMATCH", "error", "case_id"),
      row(2, "IMSI_FORMAT", "warning", "imsi"),
    ]);
    expect(groups.map((g) => [g.code, g.severity, g.count])).toEqual([
      ["CASE_ID_MISMATCH", "error", 2], ["IMEI_FORMAT", "warning", 4], ["IMSI_FORMAT", "warning", 1],
    ]);
    expect(groups[1].samples.map((s) => s.row)).toEqual([2, 3, 4]);  // only the first three examples
  });
});
