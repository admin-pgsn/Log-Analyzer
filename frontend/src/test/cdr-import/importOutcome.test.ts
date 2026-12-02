import { describe, expect, it } from "vitest";

import { type OutcomeInput, assessOutcome } from "../../lib/cdr-import/importOutcome";

const BASE: OutcomeInput = { status: "completed", fileCount: 1, filesFailed: 0, total: 10, accepted: 10, rejected: 0, duplicates: 0 };
const outcome = (over: Partial<OutcomeInput>) => assessOutcome({ ...BASE, ...over });

describe("assessOutcome (result line of a finished import)", () => {
  it("says everything was accepted only when it was", () => {
    expect(outcome({})).toMatchObject({ level: "ready", title: "Import completed: all 10 rows accepted", reasons: [] });
  });

  it("is a warning when some rows were rejected or skipped as duplicates", () => {
    const r = outcome({ status: "completed_with_errors", accepted: 7, rejected: 2, duplicates: 1 });
    expect(r.level).toBe("warning");
    expect(r.title).toBe("Completed: 7 of 10 rows imported");
    expect(r.reasons.map((x) => x.short)).toEqual(["rows rejected", "duplicates"]);
  });

  it("never reports success when no row was imported", () => {
    const r = outcome({ accepted: 0, rejected: 10 });
    expect(r.level).toBe("blocked");
    expect(r.title).toBe("No row was imported");
    expect(r.reasons[0].text).toContain("10 of 10 rows were rejected");
  });

  it("reports a failed file, or a failed import, as such, even when counts look fine", () => {
    expect(outcome({ filesFailed: 1, status: "failed", accepted: 0, total: 0 }).title).toBe("Import failed");
    const partial = outcome({ fileCount: 3, filesFailed: 1, status: "completed_with_errors", accepted: 5, total: 5 });
    expect(partial.level).toBe("blocked");
    expect(partial.title).toBe("Import incomplete: 1 of 3 file(s) failed");
    expect(partial.reasons.map((x) => x.short)).toEqual(["files failed", "partly imported"]);
  });

  it("handles rejected imports, empty files and file-level errors without row counts", () => {
    expect(outcome({ status: "rejected" }).title).toBe("Import rejected");
    expect(outcome({ total: 0, accepted: 0 }).title).toBe("The files contain no rows");
    expect(outcome({ status: "completed_with_errors" })).toMatchObject({ level: "warning", reasons: [{ short: "errors" }] });
  });
});
